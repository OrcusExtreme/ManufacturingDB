import os
import pandas as pd
import job_layout
from DB.database import SessionLocal
from DB.models import Job, SurfaceRoughness, SurfaceRoughnessArchive, Inspection
from vault_manager import archive_file

from job_manager import get_or_create_job
from natural_sort import natural_sorted

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
from vault_manager import PROCESSED_ROOT, RAW_DATA_ROOT   # 경로 기준은 vault_manager 한 곳
PROCESSED_DIR = PROCESSED_ROOT
os.makedirs(PROCESSED_DIR, exist_ok=True)


# 측정기에서 내보낸 평가곡선 CSV 를 알아보는 표식.
# 파일명은 측정 담당자/장비 설정에 따라 제각각이라("0715표면조도평가곡선파일_S2500_F950.CSV",
# "260911_1.CSV" 등) 이름이 아니라 헤더 내용으로 판별한다.
CURVE_MARKERS = ("DATAAXIS:", "XPITCH:", "PROFILENO:")


def _is_curve_csv(path, max_head_lines=80):
    """Mitutoyo 계열 평가곡선 CSV 인지 헤더를 보고 판단한다."""
    try:
        with open(path, "r", encoding="euc-kr", errors="ignore") as f:
            head = [next(f, "") for _ in range(max_head_lines)]
    except Exception:
        return False
    text = "".join(head).upper()
    # DATANUM 은 데이터 시작 위치를 알려주는 필수 표식이고,
    # 나머지 중 하나만 더 있으면 평가곡선 파일로 본다.
    if "DATANUM:" not in text:
        return False
    return any(m in text for m in CURVE_MARKERS)


def _find_curve_files(target_dir):
    """Surface_Roughness 폴더의 CSV 중 평가곡선 파일만 골라 측정 번호 순(1R, 2R, …, 10R)으로 돌려준다.

    이 순서대로 측정 행이 들어가므로(roughness_id) 글자 순서로 읽으면 10R, 11R, 1R, 20R … 순서로 쌓인다.
    """
    files = []
    try:
        names = natural_sorted(os.listdir(target_dir))
    except OSError:
        return files
    for name in names:
        full = os.path.join(target_dir, name)
        if os.path.isfile(full) and os.path.splitext(name)[1].lower() == ".csv" and _is_curve_csv(full):
            files.append(full)
    return files


def _measure_name_from(path):
    """파일명에서 측정 조건 이름을 뽑는다 (예: ..._S2800_F1050 -> S2800_F1050)."""
    base = os.path.splitext(os.path.basename(path))[0]
    parts = base.split('_')
    if len(parts) >= 3:
        return f"{parts[-2]}_{parts[-1]}"
    return base


def parse_roughness(job_folder_path, job_id=None):
    """
    job_folder_path (예: machining_raw_data/Alchemist_Test_250917) 내의 
    Surface_Roughness 폴더를 탐색하여 DB 및 Parquet으로 변환하고, Vault에 저장합니다.
    """
    target_dir = os.path.join(job_folder_path, job_layout.ROUGHNESS_DIR)
    if not os.path.exists(target_dir):
        return False
        
    folder_name = os.path.basename(os.path.normpath(job_folder_path))
    
    session = SessionLocal()
    try:
        # Job 가져오기 또는 생성 (XML 독립)
        actual_source_folder = job_id if job_id else folder_name
        job = get_or_create_job(session, actual_source_folder)
        job_pk = job.job_id
            
        # 1. 통계 파일 파싱 의존성 제거 (직접 계산으로 대체됨)
                
        # 2. 곡선 파일 파싱 및 Parquet 저장
        curve_files = _find_curve_files(target_dir)
        if not curve_files:
            csv_count = len([f for f in os.listdir(target_dir)
                             if os.path.splitext(f)[1].lower() == ".csv"])
            print(f"[Roughness Parser] {target_dir} 에서 평가곡선 CSV 를 찾지 못했습니다 "
                  f"(CSV {csv_count}개 확인)")
        else:
            print(f"[Roughness Parser] 평가곡선 CSV {len(curve_files)}개 확인: "
                  + ", ".join(os.path.basename(c) for c in curve_files))
        
        for cf in curve_files:
            try:
                measure_name = _measure_name_from(cf)
                    
                # 파일 이름에 job_pk 를 쓰지 않는다. 재수집으로 id 가 바뀌면 이름이 실제 Job 과
                # 어긋나기 때문이다. 대신 작업 폴더를 Job 계층으로 나눠 충돌을 막는다.
                _job_rec = session.query(Job).filter_by(job_id=job_pk).first()
                _sf = _job_rec.source_folder if _job_rec else None
                work_dir = os.path.join(PROCESSED_DIR, *_sf.split('/')) if _sf \
                    else os.path.join(PROCESSED_DIR, f"job_{job_pk}")
                os.makedirs(work_dir, exist_ok=True)
                parquet_path = os.path.join(work_dir, f"roughness_{measure_name}.parquet")
                
                # Parsing specific mitutoyo curve CSV
                # We skip lines until DATANUM: is found
                with open(cf, 'r', encoding='euc-kr', errors='ignore') as f:
                    lines = f.readlines()
                    
                data_start_idx = -1
                for i, line in enumerate(lines):
                    if line.startswith('DATANUM:'):
                        data_start_idx = i + 1
                        break
                        
                if data_start_idx != -1:
                    data_lines = lines[data_start_idx:]
                    parsed_data = []
                    for dl in data_lines:
                        # format: ,x_val, z_val, dummy
                        parts = dl.strip().split(',')
                        if len(parts) >= 3:
                            try:
                                x_val = float(parts[1])
                                z_val = float(parts[2])
                                parsed_data.append((x_val, z_val))
                            except ValueError:
                                pass
                                
                    if parsed_data:
                        import numpy as np
                        df = pd.DataFrame(parsed_data, columns=['X', 'Z'])
                        df.to_parquet(parquet_path, engine='pyarrow')
                        
                        # Calculate Ra, Rq, Rz directly from Z data
                        z_arr = df['Z'].values
                        mean_z = np.mean(z_arr)
                        z_centered = z_arr - mean_z
                        
                        ra_val = float(np.mean(np.abs(z_centered)))
                        rq_val = float(np.sqrt(np.mean(z_centered**2)))
                        
                        # Standard Rz Calculation (split into 5 segments, average max-min)
                        segments = np.array_split(z_centered, 5)
                        rz_vals = []
                        for seg in segments:
                            if len(seg) > 0:
                                rz_vals.append(np.max(seg) - np.min(seg))
                        rz_val = float(np.mean(rz_vals)) if rz_vals else 0.0
                        
                        # Copy to machining_raw_data
                        from vault_manager import get_rel_raw_data_path
                        raw_parquet_path = parquet_path
                        try:
                            job_record = _job_rec
                            if job_record and job_record.source_folder:
                                import shutil
                                raw_job_dir = os.path.join(RAW_DATA_ROOT, *job_record.source_folder.split('/'), job_layout.PARQUET_DIR)
                                os.makedirs(raw_job_dir, exist_ok=True)
                                raw_parquet_path = os.path.join(raw_job_dir, os.path.basename(parquet_path))
                                shutil.copy2(parquet_path, raw_parquet_path)
                        except Exception as e:
                            print(f"Failed to copy roughness parquet to raw_data: {e}")
                        
                        rel_parquet_path = get_rel_raw_data_path(raw_parquet_path)
                        
                        # Insert DB record
                        existing = session.query(SurfaceRoughness).filter_by(job_id=job_pk, measure_name=measure_name).first()
                        if existing:
                            existing.ra = ra_val
                            existing.rq = rq_val
                            existing.rz = rz_val
                            session.flush()
                            target_sr_id = existing.roughness_id
                        else:
                            sr = SurfaceRoughness(
                                job_id=job_pk,
                                measure_name=measure_name,

                                ra=ra_val,
                                rq=rq_val,
                                rz=rz_val
                            )
                            session.add(sr)
                            session.flush()
                            target_sr_id = sr.roughness_id
                        
                        # 곡선 Parquet 의 '원본 위치'도 archive 에 적는다.
                        # 예전에는 surface_roughness.profile_parquet_path 에 따로 두어,
                        # 한 파일의 위치를 알려면 두 테이블을 봐야 했다.
                        archive = session.query(SurfaceRoughnessArchive).filter_by(roughness_id=target_sr_id).first()
                        if not archive:
                            archive = SurfaceRoughnessArchive(roughness_id=target_sr_id)
                            session.add(archive)
                        archive.profile_parquet_raw_path = rel_parquet_path

                            
                        if os.path.exists(parquet_path):
                            # 보관소에는 raw_data 쪽 사본을 넣는다. archive_file 은 원본 트리
                            # 기준 상대경로로 자리를 정하므로, 작업 폴더(processed_data)에
                            # 있는 parquet_path 를 주면 보관 대상이 되지 못한다.
                            archive_file(raw_parquet_path)
                                
                        if os.path.exists(cf):
                            archive_file(cf)
            except Exception as e:
                print(f"[Roughness Parser] 곡선 파싱 에러 ({cf}): {e}")
                
        # 3. Inspection 테이블에 평균 조도 자동 계산 및 업데이트
        try:
            all_sr = session.query(SurfaceRoughness).filter_by(job_id=job_pk).all()
            if all_sr:
                valid_ra = [sr.ra for sr in all_sr if sr.ra is not None]
                valid_rz = [sr.rz for sr in all_sr if sr.rz is not None]
                
                avg_ra = sum(valid_ra) / len(valid_ra) if valid_ra else None
                avg_rz = sum(valid_rz) / len(valid_rz) if valid_rz else None
                
                if avg_ra is not None or avg_rz is not None:
                    inspection = session.query(Inspection).filter_by(job_id=job_pk).first()
                    if not inspection:
                        inspection = Inspection(job_id=job_pk)
                        session.add(inspection)
                    
                    if avg_ra is not None:
                        inspection.surface_roughness_ra = round(avg_ra, 3)
                    if avg_rz is not None:
                        inspection.surface_roughness_rz = round(avg_rz, 3)
        except Exception as e:
            print(f"[Roughness Parser] Inspection 자동 기록 에러: {e}")
            
        session.commit()
        return True
    except Exception as e:
        session.rollback()
        print(f"[Roughness Parser] 치명적 에러: {e}")
        return False
    finally:
        session.close()