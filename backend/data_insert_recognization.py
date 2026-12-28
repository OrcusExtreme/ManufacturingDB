import time
import os
import threading
import queue
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
from collections import OrderedDict

import job_layout
from vault_manager import RAW_DATA_ROOT, FAILED_ROOT
from DB.schema_patch import ensure_schema
from parsers.xml_parser import parse_xml
from parsers.tdms_parser import parse_tdms
from parsers.log_parser import parse_log
from parsers.roughness_parser import parse_roughness
from parsers.cad_parser import parse_cad
from parsers.nc_parser import parse_nc
from parsers.stepnc_xml_parser import parse_stepnc_xml
from tool_inserter import ensure_vault_tool_master_xml, is_tool_master_file, sync_from_watch_folder
from pipeline_control import is_parser_enabled, get_config
from xml_safe import peek_root_tag


def _is_tool_catalog(file_path):
    """공구 마스터로 받는 XML(<tool_catalog>)인지. 이름만 맞는 다른 XML 을 가려낸다."""
    try:
        return file_path.lower().endswith(".xml") and peek_root_tag(file_path) == "tool_catalog"
    except OSError:         # 아직 복사 중이거나 다른 프로그램이 쥐고 있다
        return False


def files_at_startup(watch_dir):
    """수집기를 켤 때 다시 훑을 기존 파일들 (os.walk 순서).

    감시 폴더 루트에 공구 마스터 XML 과 CSV · XLSX 가 함께 있으면 XML 만 넘긴다. 이름순으로는 CSV 가 먼저라, 둘 다
    넘기면 CSV 를 반영하면서 보관본이 새로 쓰이고 뒤따르는 XML 은 '보관본보다 오래된 파일' 로 버려진다.
    실행 중에 새로 놓이는 파일에는 이 규칙이 없다. 사람이 방금 넣은 파일이라 종류와 관계없이 본다.
    """
    for root_dir, _dirs, files in os.walk(watch_dir):
        paths = [os.path.join(root_dir, name) for name in files]
        if root_dir == watch_dir:
            masters = [path for path in paths if is_tool_master_file(path)]
            if any(_is_tool_catalog(path) for path in masters):
                extra = [path for path in masters if not path.lower().endswith(".xml")]
                paths = [path for path in paths if path not in extra]
                for path in extra:
                    print(f"[알림] 공구 마스터 XML 이 함께 있어 건너뜁니다: {path}")
        yield from paths


class MachiningDataHandler(FileSystemEventHandler):
    def __init__(self, max_cache_size=10000, watch_dir=RAW_DATA_ROOT):
        super().__init__()
        self.watch_dir = os.path.abspath(watch_dir)
        self.processed_files = OrderedDict()
        self.max_cache_size = max_cache_size
        self.file_queue = queue.Queue()

        self.worker_thread = threading.Thread(target=self._process_queue, daemon=True)
        self.worker_thread.start()

        # 삭제 감지도 수집과 같은 '큐 + 워커 하나' 구조로 처리한다.
        # 예전에는 삭제 이벤트마다 스레드를 새로 띄웠는데, 폴더를 하나 지우면 그 안의 파일 수만큼
        # 이벤트가 쏟아져 스레드가 그만큼 생기고 각자 DB 세션을 잡았다. 실측에서 파일 14개짜리
        # Job 폴더를 지우자 15개가 한꺼번에 붙어 커넥션 풀(5+10)이 고갈되고
        # "QueuePool limit ... connection timed out" 으로 대부분이 30초 대기 후 실패했다.
        # 복원은 결국 한 스레드가 해냈지만, 더 큰 폴더였다면 복원 자체가 실패할 수 있었다.
        self.delete_queue = queue.Queue()
        self.delete_worker = threading.Thread(target=self._process_delete_queue, daemon=True)
        self.delete_worker.start()

    def _mark_processed(self, file_path):
        self.processed_files[file_path] = True
        if len(self.processed_files) > self.max_cache_size:
            self.processed_files.popitem(last=False)

    def on_created(self, event):
        if event.is_directory:
            return
        if job_layout.is_ignored_file(event.src_path):
            return
        self.file_queue.put(event.src_path)

    def on_modified(self, event):
        if event.is_directory:
            return
        self._read_again(event.src_path)

    def _read_again(self, path):
        """내용이 바뀌었을 수 있는 파일이다. 이미 처리했다는 표시를 지우고 다시 넣는다."""
        if job_layout.is_ignored_file(path):
            return
        self.processed_files.pop(os.path.normpath(path), None)
        self.file_queue.put(path)

    def on_moved(self, event):
        """폴더 안에서 파일 이름을 바꿨다 (다른 폴더로 옮기면 Windows 는 지우고 새로 만든 것으로 알린다).

        새 이름은 고친 파일처럼 다시 읽고 옛 이름은 지운 파일처럼 본다. 엑셀처럼 임시 파일에 적은 뒤 이름을 바꿔 덮는 프로그램이
        저장한 파일도 이렇게 온다. 폴더 이름을 바꾼 것은 여기서 다루지 않는다. 수집기를 다시 켤 때 새 폴더로 읽는다.
        """
        if event.is_directory or event.is_synthetic or not os.path.isfile(event.dest_path):
            return
        self.processed_files.pop(os.path.normpath(event.src_path), None)
        self._read_again(event.dest_path)
        folder = (self._rel_parts(event.src_path) or [])[:-1]
        if folder and not job_layout.is_ignored_file(event.src_path):
            self.delete_queue.put(tuple(folder))

    @staticmethod
    def _rel_parts(path):
        """감시 폴더(machining_raw_data) 아래의 경로를 단계별로. 그 아래가 아니면 None."""
        parts = os.path.normpath(path).split(os.sep)
        try:
            return [p for p in parts[parts.index("machining_raw_data") + 1:] if p]
        except ValueError:
            return None

    def on_deleted(self, event):
        path_norm = os.path.normpath(event.src_path)
        self.processed_files.pop(path_norm, None)

        # 운영체제가 만들었다 지우는 부수 파일(desktop.ini 등)은 수집도 안 하므로
        # 사라져도 복원할 것이 없다. 수집 쪽과 같은 기준으로 여기서도 먼저 거른다.
        if not event.is_directory and job_layout.is_ignored_file(path_norm):
            return

        rel_parts = self._rel_parts(path_norm)
        if rel_parts is None:
            return

        # 아래 판단은 '경로 깊이'로 프로젝트/부품/Job 단계를 가른다. 그래서 지워진 것이
        # 파일이면 파일 이름을 빼고 '그 파일이 들어 있던 폴더'를 기준으로 삼아야 한다.
        # 예전에는 파일 이름을 그대로 한 단계로 세어서, 프로젝트 폴더에 떨어진 파일 하나가
        # 'Part 폴더가 지워졌다'로 해석됐다 (예: Alchemist/desktop.ini -> Part 삭제로 오인).
        #
        # Windows 는 폴더가 지워져도 파일이 지워졌다고 알리고, 휴지통으로 보낸 폴더는 그 안의 파일을 따로 알리지 않는다
        # (watchdog 6). 그래서 Job 폴더를 지우면 부품까지만 알게 되고, 프로젝트 폴더를 지우면 여기에 이름 하나만 온다.
        # 이때는 그 이름의 프로젝트가 DB 에 있는지 본다.
        if not event.is_directory and rel_parts:
            if len(rel_parts) > 1:
                rel_parts = rel_parts[:-1]
            elif is_tool_master_file(rel_parts[0]):
                return

        # 워커 하나가 모아서 처리한다 (여기서 스레드를 띄우지 않는다)
        self.delete_queue.put(tuple(rel_parts))

    def _process_delete_queue(self):
        """삭제 이벤트를 잠깐 모았다가 중복을 걷어내고 한 번에 처리한다."""
        while True:
            pending = {self.delete_queue.get()}

            # 폴더 하나를 지우면 파일 수만큼 이벤트가 연달아 들어온다.
            # 1.5초 동안 들어오는 것을 모두 모아 같은 대상을 한 번만 처리한다.
            deadline = time.time() + 1.5
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                try:
                    pending.add(self.delete_queue.get(timeout=remaining))
                except queue.Empty:
                    break

            try:
                self._auto_restore(pending)
            except Exception as e:
                print(f"[자동 복원 에러]: {e}")

    def _auto_restore(self, pending_parts):
        """모아 둔 삭제 대상들을 세션 하나로 판정하고, Job 마다 · 공정계획이 있는 부품마다 한 번만 복원한다."""
        from DB.database import SessionLocal
        from parsers.stepnc_xml_parser import plans_left_in_job
        from recovery_engine import restore_part_stepnc_plans, restore_single_job_to_raw_data

        db = SessionLocal()
        try:
            target_jobs = {}
            plan_parts = set()
            missing_targets = []
            for rel_parts in pending_parts:
                jobs = self._resolve_deleted_target(db, list(rel_parts))
                if jobs:
                    for job in jobs:
                        target_jobs[job.job_id] = job
                elif rel_parts:
                    missing_targets.append('/'.join(rel_parts))
                plan_parts.update(self._resolve_deleted_plans(db, list(rel_parts)))

            if not target_jobs and not plan_parts:
                for name in sorted(set(missing_targets)):
                    print(f"\n[자동 복원 알림] 삭제 감지된 '{name}'는 DB에 등록된 가공 이력이 없어 복원 대상에서 제외됩니다.")
                return

            watch_dir = RAW_DATA_ROOT
            for job in target_jobs.values():
                sf = job.source_folder or f"Job_{job.job_id}"
                dest_dir = os.path.join(watch_dir, *sf.split('/'))

                # 폴더가 없거나 비었으면 복원. processed_parquet 만 있는 것도 지워진 폴더다: 폴더를 지운 직후에 변환기가
                # 보관소의 TDMS 로 산출물을 다시 만들어 넣으면, 원본이 하나도 없는데 '남아 있는 폴더'로 보인다.
                if not os.path.exists(dest_dir) or set(os.listdir(dest_dir)) <= {job_layout.PARQUET_DIR}:
                    print(f"\n[자동 복원 트리거] {sf} (Job ID: {job.job_id}) 유실 감지 -> Vault/DB에서 자동 복원을 진행합니다.")
                    try:
                        dest, count = restore_single_job_to_raw_data(job.job_id)
                    except Exception as e:      # 한 Job 이 실패해도 나머지는 되돌린다
                        print(f"[자동 복원 에러] {sf}: {e}")
                        continue
                    if count > 0:
                        print(f"[자동 복원 완료] {sf}에 총 {count}개의 파일이 복구되었습니다.\n")
                        if os.path.exists(dest_dir):
                            for root_d, _, files in os.walk(dest_dir):
                                for f in files:
                                    self._mark_processed(os.path.normpath(os.path.join(root_d, f)))
                    continue

                left = plans_left_in_job(job)
                if left:
                    print(f"\n[공정계획] {sf} 이(가) 따르던 계획 파일이 없어져, 남아 있는 계획을 다시 읽습니다: "
                          f"{', '.join(os.path.basename(path) for path in left)}")
                    for path in left:
                        self._read_again(path)

            for part_code in sorted(plan_parts):
                try:
                    restored = restore_part_stepnc_plans(part_code)
                except Exception as e:
                    print(f"[자동 복원 에러] 공정계획(부품 {part_code}): {e}")
                    continue
                for path in restored:
                    self._mark_processed(os.path.normpath(path))
                    rel = os.path.relpath(path, watch_dir).replace(os.sep, '/')
                    print(f"\n[자동 복원 완료] DB에 등록된 공정계획이라 되돌렸습니다: {rel}")
        finally:
            db.close()

    def _resolve_deleted_plans(self, db, rel_parts):
        """지워진 경로에 공정계획 파일(STEPNC_Plans/)이 있었을 수 있는 부품들의 번호.

        계획은 Job 이 없어도 있을 수 있어 Job 으로는 찾지 못한다. 실제로 없어졌는지는 restore_part_stepnc_plans 가 본다.
        """
        from DB.models import Workplan, WorkplanFileArchive
        from job_manager import PLAN_SOURCE_STEPNC

        if len(rel_parts) > 2 and not job_layout.is_stepnc_dir(rel_parts[2]):
            return []
        plans = (db.query(Workplan.part_code).join(WorkplanFileArchive, WorkplanFileArchive.workplan_id == Workplan.workplan_id)
                 .filter(Workplan.plan_source == PLAN_SOURCE_STEPNC))
        if rel_parts:
            prefix = '/'.join(rel_parts[:2]) + '/'
            plans = plans.filter(WorkplanFileArchive.stepnc_xml_raw_path.startswith(prefix, autoescape=True))
        return [part_code for (part_code,) in plans.distinct()]

    def _resolve_deleted_target(self, db, rel_parts):
        """지워진 경로가 어떤 Job 들에 해당하는지 찾는다 (경로 깊이로 단계 판정)."""
        from DB.models import Job

        target_jobs = []
        if len(rel_parts) == 0:
            # machining_raw_data 폴더 자체가 통째로 삭제된 경우 -> 전체 복원
            target_jobs = db.query(Job).all()
        elif len(rel_parts) == 1:
            # 프로젝트 단위 폴더 삭제 (예: TestProject, Alchemist)
            proj = rel_parts[0]
            # 프로젝트 이름은 part 테이블 하나에서만 읽는다 (Job 쪽 사본 제거).
            from DB.models import Part, Workplan
            target_jobs = (db.query(Job)
                           .outerjoin(Workplan, Workplan.workplan_id == Job.workplan_id)
                           .outerjoin(Part, Part.part_code == Workplan.part_code)
                           .filter((Part.project_code == proj)
                                   | (Job.source_folder.like(f"{proj}/%")))
                           .all())
        elif len(rel_parts) == 2:
            # Part 단위 폴더 삭제 (예: Alchemist/Bracket)
            prefix = f"{rel_parts[0]}/{rel_parts[1]}/"
            target_jobs = db.query(Job).filter(Job.source_folder.like(f"{prefix}%")).all()
        else:
            # Job 단위 또는 개별 파일 삭제 (예: Alchemist/Bracket/1 또는 .../metadata.xml)
            if rel_parts[2] == job_layout.CAD_DIR:
                # Part 레벨 CAD 파일 삭제 감지 시 Part에 속한 Job의 CAD 복원
                prefix = f"{rel_parts[0]}/{rel_parts[1]}/"
                target_jobs = db.query(Job).filter(Job.source_folder.like(f"{prefix}%")).all()
            else:
                # STEPNC_Plans 는 Job 폴더가 아니라 여기서 아무 Job 도 나오지 않는다 (_resolve_deleted_plans 가 맡는다).
                # 폴더 번호로 job_id 를 찾지 않는다. 둘은 다를 수 있어서 지우지 않은 다른 폴더의 Job 이 함께 잡혔다.
                sf = f"{rel_parts[0]}/{rel_parts[1]}/{rel_parts[2]}"
                target_jobs = db.query(Job).filter(Job.source_folder == sf).all()

        return target_jobs
        
    def _process_queue(self):
        while True:
            file_path = self.file_queue.get()
            if file_path is None:
                break
            try:
                self.handle_file(file_path)
            except Exception as e:
                print(f"[오류] Worker 스레드 파일 처리 중 오류 ({file_path}): {e}")
            finally:
                self.file_queue.task_done()

    def wait_for_file_ready(self, file_path, max_retries=20, delay=0.5):
        """
        파일 접근 권한(Lock)이 해제되고, 파일 크기가 일정하게 유지될 때까지 대기합니다.
        네트워크 환경(NAS/SMB)에서 파일 복사가 지연될 때 파싱 오류를 방어합니다.
        """
        previous_size = -1
        for _ in range(max_retries):
            try:
                with open(file_path, 'rb'):
                    pass
                current_size = os.path.getsize(file_path)
                if current_size == previous_size:
                    return True
                previous_size = current_size
            except (PermissionError, IOError, OSError):
                pass
            time.sleep(delay)
        return False

    def handle_file(self, file_path):
        file_path_norm = os.path.normpath(file_path)

        if file_path_norm in self.processed_files:
            return

        # 이미 사라진 경로에 대한 뒤늦은 이벤트(하위 폴더로 옮겼거나 삭제된 경우)는 바로 넘어간다.
        # 그냥 두면 wait_for_file_ready 가 10초를 기다린 뒤에야 포기해서, 단일 워커 스레드가
        # 그 시간 동안 뒤에 쌓인 진짜 파일들을 처리하지 못한다.
        if not os.path.exists(file_path_norm):
            return

        file_extension = os.path.splitext(file_path_norm)[1].lower()
        file_name = os.path.basename(file_path_norm)

        # 공구 마스터 파일(공구 마스터.xml · .csv 등)인 경우 별도로 처리하고 종료.
        # 일반 .csv(조도 데이터) · .xml(장비 XML)보다 먼저 걸러야 그쪽 파서로 넘어가지 않는다.
        # 옛 실험실 시트(실험실 공구 정리.xlsx)도 여기로 오지만, 입력기가 형식을 보고 반영을 거부한다.
        # 기동 시 스캔으로 다시 들어온 같은 파일·옛 파일은 입력기가 걸러 낸다 (sync_from_watch_folder).
        if is_tool_master_file(file_name):
            # 공구 마스터는 감시 폴더 바로 아래에 놓은 파일만이다. Job 폴더에 참고로 넣어 둔 사본이 공구 목록을
            # 통째로 바꾸면 안 된다. 다른 자료로도 읽지 않는다 (.csv 는 조도, .xml 은 장비 XML 로 오인된다).
            folder = os.path.dirname(os.path.abspath(file_path_norm))
            if os.path.normcase(folder) != os.path.normcase(self.watch_dir):
                print(f"[경고] 공구 마스터는 감시 폴더({self.watch_dir}) 바로 아래에 놓은 파일만 반영합니다. "
                      f"이 파일은 처리하지 않았습니다: {file_path_norm}")
                self._mark_processed(file_path_norm)
                return
            if not self.wait_for_file_ready(file_path_norm):
                print(f"[오류] 공구 마스터 파일이 준비되지 않았습니다: {file_path_norm}")
                return
            # 읽기 전에 표시한다. 읽는 동안 파일이 다시 바뀌면 on_modified 가 표시를 지우고 한 번 더 넣는다.
            self._mark_processed(file_path_norm)
            if file_extension == '.xml' and not _is_tool_catalog(file_path_norm):
                print(f"[경고] 맨 바깥 태그가 <tool_catalog> 인 XML 만 공구 마스터로 반영합니다. "
                      f"이 파일은 처리하지 않았습니다: {file_path_norm}")
                return
            sync_from_watch_folder(file_path_norm)
            return

        # 지원하는 파일 확장자인지 먼저 확인 (desktop.ini 등 불필요한 시스템 파일 무시)
        valid_extensions = {'.step', '.stp', '.stl', '.txt', '.csv', '.fpk', '.xml', '.tdms', '.log', '.nc'}
        if file_extension not in valid_extensions:
            return

        # 일반 가공 파일 네트워크 복사 등으로 인해 지연될 경우를 대비해 완전한 전송 대기
        if not self.wait_for_file_ready(file_path_norm):
            print(f"[오류] 파일 전송이 완료되지 않았거나 접근 권한이 해제되지 않았습니다: {file_path_norm}")
            return

        # 성공적으로 열리고 전송이 끝나면 처리 대상
        self._mark_processed(file_path_norm)

        # 계층형 폴더 구조 분석:
        #   machining_raw_data / Project / Part / CAD_Files / 도면
        #   machining_raw_data / Project / Part / STEPNC_Plans / 공정계획 XML
        #   machining_raw_data / Project / Part / JobID / {XML|Log|TDMS|NC|Surface_Roughness|etc} / 파일
        parts = file_path_norm.split(os.sep)
        try:
            # 마지막 occurrence 를 쓴다. 어떤 이유로든 raw_data 안에 원본 트리가 중첩돼
            # 들어오면(`.../machining_raw_data/data/machining_raw_data/Alchemist/...`),
            # 첫 occurrence 를 쓰면 'data/machining_raw_data/Alchemist' 를 프로젝트·부품·
            # 차수로 읽어 엉뚱한 Job 을 만든다. 안쪽 기준이 언제나 올바른 해석이다.
            raw_idx = len(parts) - 1 - parts[::-1].index("machining_raw_data")
            rel_parts = parts[raw_idx + 1:] # Project, Part, JobID, ...
        except ValueError:
            return

        if len(rel_parts) < 3:
            # Project/Part/ 파일은 처리 불가
            return

        # Job 폴더 바로 아래 떨어진 파일은 확장자에 맞는 하위 폴더로 옮긴 뒤 처리한다.
        # (장비가 예전 방식으로 한 폴더에 쏟아내도 구조가 저절로 정리된다)
        is_stepnc_plan = job_layout.is_stepnc_dir(rel_parts[2])
        if len(rel_parts) == 4 and rel_parts[2] != job_layout.CAD_DIR and not is_stepnc_plan:
            moved = job_layout.relocate_into_subdir(file_path_norm)
            if os.path.normpath(moved) != file_path_norm:
                print(f"[정리] {file_name} -> {os.path.basename(os.path.dirname(moved))}/ 로 이동")
                file_path_norm = os.path.normpath(moved)
                # 이동으로 생기는 watchdog 생성 이벤트가 같은 파일을 두 번 처리하지 않도록 미리 표시
                self._mark_processed(file_path_norm)
                parts = file_path_norm.split(os.sep)
                rel_parts = parts[len(parts) - 1 - parts[::-1].index("machining_raw_data") + 1:]

        # 하위 폴더 이름은 사람이 손으로 만들면 대소문자가 섞이므로 표준 표기로 맞춰 본다.
        sub_kind = job_layout.canonical_subdir(rel_parts[3]) if len(rel_parts) > 4 else None

        # 폴더가 한 겹 더 감싸인 채로 들어오는 경우가 있다
        # (예: 이미 있는 Job 폴더 위로 같은 이름의 폴더를 통째로 복사해 {Job}/{Job}/TDMS/... 가 됨).
        # 그때도 자료 종류를 알아볼 수 있도록 Job 폴더와 파일 사이의 모든 단계에서 아는 이름을 찾는다.
        # 확장자만으로 가르면 조도 CSV 가 CNC 로그로 넘어가 헤더 검사에 걸려 조용히 버려진다.
        if sub_kind is None and len(rel_parts) > 4:
            for segment in reversed(rel_parts[3:-1]):
                guess = job_layout.canonical_subdir(segment)
                if guess:
                    sub_kind = guess
                    break

        # 공정계획 폴더 안에는 분류 폴더가 없다. 그 안에 etc 같은 폴더를 만들어도 Job 의 파일로 읽지 않는다.
        if is_stepnc_plan:
            sub_kind = None

        if sub_kind == job_layout.PARQUET_DIR:
            return      # 시스템이 만든 산출물이라 다시 수집할 필요가 없다

        if sub_kind == job_layout.ETC_DIR:
            project_name = rel_parts[0]
            part_name = rel_parts[1]
            folder_level_3 = rel_parts[2]
            current_job_id = f"{project_name}/{part_name}/{folder_level_3}"
            
            print(f"[Vault 백업] etc 참고용 파일을 안전 보관소(Vault)에 백업합니다: {file_path_norm}")
            from job_manager import get_or_create_job
            from DB.database import SessionLocal
            from vault_manager import archive_file
            
            db_s = SessionLocal()
            try:
                # get_or_create_job 은 flush 로 PK 를 확정한다. 여기서 커밋하지 않으면
                # close() 가 롤백하면서 Part·Workplan·Job 번호 3개가 그대로 소멸한다
                # (InnoDB 는 롤백해도 auto-increment 를 돌려주지 않는다).
                # 그래서 etc 파일 하나가 들어올 때마다 job_id 가 한 칸씩 밀렸다.
                get_or_create_job(db_s, current_job_id)
                db_s.commit()
                archive_file(file_path_norm)
            except Exception as e_etc:
                db_s.rollback()
                print(f"[etc Vault 백업 에러]: {e_etc}")
            finally:
                db_s.close()
            return
            
        project_name = rel_parts[0]
        part_name = rel_parts[1]
        folder_level_3 = rel_parts[2] # JobID 또는 CAD_Files · STEPNC_Plans

        is_cad = folder_level_3 == job_layout.CAD_DIR
        is_roughness = sub_kind == job_layout.ROUGHNESS_DIR
        current_job_id = None
        if not is_cad and not is_stepnc_plan:
            current_job_id = f"{project_name}/{part_name}/{folder_level_3}"

        print(f"[처리] 파일 감지: {file_path_norm}")

        # 어느 하위 폴더에 있느냐로 자료 종류를 정하고, 확장자는 그 안에서 다시 확인한다.
        # (예전처럼 Job 루트에 남아 있는 파일은 sub_kind 가 없으므로 확장자만으로 판단한다)
        if get_config().get("paused", False):
            print(f"  -> [파이프라인 일시중지] 수집이 중지된 상태이므로 처리를 건너뜁니다: {file_name}")
            return

        try:
            if is_cad:
                if file_extension in ['.step', '.stp', '.stl']:
                    if not is_parser_enabled('cad'):
                        print(f"  -> [파서 비활성화] CAD 파서가 꺼져 있어 처리를 건너뜁니다: {file_name}")
                        return
                    self.process_cad(file_path_norm, project_name, part_name)
            elif is_stepnc_plan:
                if file_extension != '.xml':
                    print(f"  -> [알림] {job_layout.STEPNC_DIR} 폴더에는 공정계획 XML 만 넣습니다. "
                          f"처리하지 않았습니다: {file_name}")
                    return
                if not is_parser_enabled('xml'):
                    print(f"  -> [파서 비활성화] XML 파서가 꺼져 있어 처리를 건너뜁니다: {file_name}")
                    return
                self.process_stepnc_plan(file_path_norm, project_name, part_name)
            elif is_roughness:
                if file_extension in ['.txt', '.csv', '.fpk']:
                    if not is_parser_enabled('roughness'):
                        print(f"  -> [파서 비활성화] 표면 조도 파서가 꺼져 있어 처리를 건너뜁니다: {file_name}")
                        return
                    self.process_roughness(file_path_norm, current_job_id)
            elif sub_kind == job_layout.XML_DIR or (sub_kind is None and file_extension == '.xml'):
                if file_extension == '.xml':
                    if not is_parser_enabled('xml'):
                        print(f"  -> [파서 비활성화] XML 파서가 꺼져 있어 처리를 건너뜁니다: {file_name}")
                        return
                    self.process_xml(file_path_norm, current_job_id)
            elif sub_kind == job_layout.TDMS_DIR or (sub_kind is None and file_extension == '.tdms'):
                if file_extension == '.tdms':
                    if not is_parser_enabled('tdms'):
                        print(f"  -> [파서 비활성화] TDMS 파서가 꺼져 있어 처리를 건너뜁니다: {file_name}")
                        return
                    self.process_tdms(file_path_norm, current_job_id)
            elif sub_kind == job_layout.NC_DIR or (sub_kind is None and file_extension == '.nc'):
                if file_extension == '.nc':
                    if not is_parser_enabled('nc'):
                        print(f"  -> [파서 비활성화] NC 파서가 꺼져 있어 처리를 건너뜁니다: {file_name}")
                        return
                    self.process_nc(file_path_norm, current_job_id)
            elif sub_kind == job_layout.LOG_DIR or (sub_kind is None and file_extension in ['.csv', '.log']):
                if file_extension in ['.csv', '.log']:
                    if not is_parser_enabled('log'):
                        print(f"  -> [파서 비활성화] CNC 로그 파서가 꺼져 있어 처리를 건너뜁니다: {file_name}")
                        return
                    self.process_log(file_path_norm, current_job_id)
        except Exception as e:
            print(f"[오류] 파일 처리 중 에러 발생 ({file_path}): {e}")
            import shutil
            from datetime import datetime
            
            try:
                # DLQ: 파싱에 실패한 파일은 격리 보관소로 옮겨 재처리 루프를 끊는다
                failed_dir = FAILED_ROOT
                os.makedirs(failed_dir, exist_ok=True)
                
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                original_filename = os.path.basename(file_path_norm)
                failed_file_name = f"{timestamp}_{original_filename}"
                failed_path = os.path.join(failed_dir, failed_file_name)
                
                shutil.move(file_path_norm, failed_path)
                print(f"[DLQ] 실패한 파일을 격리 폴더로 이동했습니다: {failed_path}")
            except Exception as move_error:
                print(f"[오류] 실패한 파일 이동 중 에러 발생: {move_error}")

    def process_xml(self, file_path, job_id=None):
        parse_xml(file_path, job_id)
        
    def process_stepnc_plan(self, file_path, project_name, part_name):
        """부품 폴더에 미리 넣은 공정계획. Job 은 만들지 않는다."""
        parse_stepnc_xml(file_path, project_code=project_name, part_name=part_name)

    def process_tdms(self, file_path, job_id=None):
        parse_tdms(file_path, job_id)

    def process_log(self, file_path, job_id=None):
        parse_log(file_path, job_id)
            
    def process_roughness(self, file_path, job_id=None):
        job_folder_path = os.path.dirname(os.path.dirname(file_path))
        parse_roughness(job_folder_path, job_id=job_id)
            
    def process_cad(self, file_path, project_name, part_name):
        parse_cad(file_path, project_name, part_name)

    def process_nc(self, file_path, job_id=None):
        parse_nc(file_path, job_id)

def start_pipeline(watch_dir):
    # 새 기능으로 늘어난 컬럼이 빠져 있으면 채운 뒤 시작한다 (이미 있으면 아무 것도 하지 않음)
    ensure_schema()

    # 원본 백업 보관소가 어디인지, 실제로 쓸 수 있는지 시작할 때 못박아 둔다.
    # 보관소를 프로젝트 밖(DB 설치 폴더 등)으로 뺄 수 있게 되면서 "백업이 어디에 쌓이는지"가
    # 눈에 안 보이면 안 되는 정보가 됐다. 쓸 수 없는 상태면 파일이 들어오기 전에 알아야 한다.
    from vault_manager import ensure_vault_root
    vault_ok, vault_msg = ensure_vault_root()
    print(f"[알림] {vault_msg}")
    if not vault_ok:
        print("[경고] 원본 백업이 저장되지 않습니다. .env 의 ORCUS_DB_DATA_DIR /"
              " ORCUS_VAULT_ROOT 설정과 폴더 권한을 확인하세요.")
    else:
        # 기존 파일을 훑기 전에 한다. 감시 폴더의 공구 마스터가 먼저 반영되면 만들 필요가 없어진다.
        ensure_vault_tool_master_xml()

    try:
        from recovery_engine import backfill_missing_job_metadata
        backfill_missing_job_metadata()
    except Exception as b_err:
        print(f"[경고] Job 메타데이터 Backfill 실행 중 오류: {b_err}")

    # 원본 복원 검증은 화면에서 빠지고 여기(백그라운드)에서만 주기적으로 수행된다.
    try:
        from integrity_monitor import start_background_verification
        start_background_verification()
    except Exception as v_err:
        print(f"[경고] 원본 복원 검증 백그라운드 시작 실패: {v_err}")

    # 가공 시각의 외기 온습도·날씨는 파서가 아니라 별도 스레드가 채운다 (backend/weather_service.py).
    # 파서 안에서 인터넷을 부르면 네트워크가 느릴 때 이 워커 하나로 도는 수집 전체가 멈춘다.
    try:
        from weather_service import start_weather_autofill
        start_weather_autofill()
    except Exception as w_err:
        print(f"[경고] 날씨 자동 기록 시작 실패: {w_err}")

    event_handler = MachiningDataHandler(watch_dir=watch_dir)
    
    print(f"[알림] 기존 파일 스캔 중... ({watch_dir})")
    
    # 1-pass 스캔: 기존 파일들을 큐에 적재
    for file_path in files_at_startup(watch_dir):
        event_handler.file_queue.put(file_path)

    observer = Observer()
    observer.schedule(event_handler, watch_dir, recursive=True)
    observer.start()
    
    print(f"[시작] [{watch_dir}] 디렉토리 모니터링 시작 (종료: Ctrl+C)")
    
    try:
        while True:
            time.sleep(1) # CPU 점유율을 낮추기 위한 대기
    except KeyboardInterrupt:
        observer.stop()
        print("\n파이프라인을 종료합니다.")
    observer.join()

if __name__ == "__main__":
    # 실제 CNC/DAQ 장비 데이터가 저장되는 공유 폴더 경로 지정 (Project 폴더 내)
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    WATCH_DIRECTORY = RAW_DATA_ROOT
    
    # 테스트를 위해 폴더가 없으면 생성
    if not os.path.exists(WATCH_DIRECTORY):
        os.makedirs(WATCH_DIRECTORY)
        
    start_pipeline(WATCH_DIRECTORY)