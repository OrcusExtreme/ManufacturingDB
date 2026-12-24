-- V3.3.4 로 새로 설치한 DB 의 구조 (models.py 의 create_all 을 MySQL 8.0.46 에서 실행한 뒤 SHOW CREATE TABLE).
--
-- 업그레이드 시험의 출발점이다. 고치지 않는다. 컬럼을 더할 때는 models.py 와 schema_patch.PENDING_COLUMNS 를 고친다.
--   test_schema_patch.py    이 파일 + PENDING_COLUMNS = 지금의 models.py 인지 (한쪽만 고친 것을 잡는다)
--   verify_schema_patch.py  이 구조에서 출발해 실제 MySQL 로 올려 본다

CREATE TABLE `app_pending_signup` (
  `pending_id` int NOT NULL AUTO_INCREMENT,
  `username` varchar(50) NOT NULL COMMENT '가입할 아이디',
  `worker_name` varchar(50) NOT NULL COMMENT '작업자 이름',
  `password_hash` varchar(255) NOT NULL COMMENT 'PBKDF2 해시 (평문 저장 안 함)',
  `created_at` datetime DEFAULT NULL COMMENT '신청 시각',
  PRIMARY KEY (`pending_id`),
  UNIQUE KEY `username` (`username`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='관리자 승인 대기 중인 가입 신청';

CREATE TABLE `app_user` (
  `user_id` int NOT NULL AUTO_INCREMENT,
  `username` varchar(50) NOT NULL COMMENT '로그인 아이디',
  `password_hash` varchar(255) NOT NULL COMMENT 'PBKDF2 해시 (평문 저장 안 함)',
  `worker_name` varchar(50) NOT NULL COMMENT '작업자 이름 (env_memo 에 기록)',
  `created_at` datetime DEFAULT NULL COMMENT '가입 시각',
  `last_login_at` datetime DEFAULT NULL COMMENT '마지막 로그인 시각',
  PRIMARY KEY (`user_id`),
  UNIQUE KEY `username` (`username`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='대시보드 로그인 계정 (작업자 이름 포함)';

CREATE TABLE `part` (
  `part_code` int NOT NULL AUTO_INCREMENT COMMENT '부품 고유 번호 (1부터 자동 증가)',
  `part_name` varchar(100) NOT NULL COMMENT '부품 이름 (수집 폴더 {프로젝트}/{부품})',
  `project_code` varchar(50) DEFAULT NULL COMMENT '프로젝트 (수집 폴더 {프로젝트}/{부품})',
  `material_code` varchar(50) DEFAULT NULL COMMENT '소재 (업로드 화면에서 입력, XML MaterialCode 는 비어 있을 때만)',
  `stock_x` float DEFAULT NULL COMMENT '소재(블록) 크기 X (mm, 공작물 X 방향, ISO 14649 rawpiece). 없으면 가공 형상 분류를 기록하지 않음',
  `stock_y` float DEFAULT NULL COMMENT '소재(블록) 크기 Y (mm, 공작물 Y 방향)',
  `stock_z` float DEFAULT NULL COMMENT '소재(블록) 두께 Z (mm, 윗면이 공작물 Z0)',
  `stock_origin` varchar(20) DEFAULT NULL COMMENT '공작물 원점 위치: corner(소재 윗면의 X·Y 가장 작은 모서리, 기본) / center(윗면 가운데)',
  PRIMARY KEY (`part_code`),
  UNIQUE KEY `part_name` (`part_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='가공 대상 부품 마스터 정보';

CREATE TABLE `tool` (
  `tool_id` int NOT NULL AUTO_INCREMENT,
  `tool_code` varchar(20) DEFAULT NULL COMMENT '매거진 포트 T번호 (T01·T06). 미장착 재고는 NULL',
  `manufacturer` varchar(50) DEFAULT NULL COMMENT '제조사명',
  `model_code` varchar(100) DEFAULT NULL COMMENT '제조사 카탈로그 형번',
  `iso14649_class` varchar(50) DEFAULT NULL COMMENT 'ISO 14649-111 공구 엔티티 (ENDMILL, TWIST_DRILL ...)',
  `hand_of_cut` varchar(10) DEFAULT 'RIGHT' COMMENT '절삭 방향 (RIGHT/LEFT/NEUTRAL)',
  `cutter_diameter` decimal(6,3) DEFAULT NULL COMMENT '직경 Dc',
  `shank_diameter` decimal(6,3) DEFAULT NULL COMMENT '생크 직경 Ds / Dcon',
  `cutting_edge_length` decimal(6,2) DEFAULT NULL COMMENT '절삭날 길이 APMX / Lc',
  `overall_length` decimal(6,2) DEFAULT NULL COMMENT '전체 길이 OAL',
  `usable_length` decimal(6,2) DEFAULT NULL COMMENT '유효장 LU',
  `corner_radius` decimal(5,3) DEFAULT '0.000' COMMENT '코너 R / 볼 반경 RE',
  `point_angle` decimal(5,2) DEFAULT NULL COMMENT '드릴 선단각 (°)',
  `approach_angle` decimal(5,2) DEFAULT NULL COMMENT '진입각 KAPR (°)',
  `helix_angle` decimal(4,2) DEFAULT NULL COMMENT '비틀림각 (°)',
  `number_of_teeth` int DEFAULT '1' COMMENT '날 수 Z',
  `tool_material` varchar(30) DEFAULT NULL COMMENT '모재 재질 (CARBIDE, HSS ...)',
  `coating_type` varchar(50) DEFAULT NULL COMMENT '코팅 (TiAlN, DLC, UNCOATED ...)',
  `coolant_through` tinyint(1) DEFAULT '0' COMMENT '내부 급유 지원',
  `stock_count` int DEFAULT '0' COMMENT '재고 수량',
  `gauge_length` decimal(6,3) DEFAULT NULL COMMENT '홀더 장착 후 게이지 라인 길이 (mm)',
  `memo` text COMMENT '비고',
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP COMMENT '등록 시각',
  `updated_at` datetime DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '수정 시각',
  PRIMARY KEY (`tool_id`),
  UNIQUE KEY `tool_code` (`tool_code`),
  CONSTRAINT `chk_tool_mounted_complete` CHECK (((`tool_code` is null) or ((`iso14649_class` is not null) and (`cutter_diameter` is not null) and (`number_of_teeth` is not null))))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='공구 마스터 (ISO 14649 기반, 매거진 장착 공구 + 미장착 재고)';

CREATE TABLE `app_session` (
  `session_id` int NOT NULL AUTO_INCREMENT,
  `token_hash` varchar(64) NOT NULL COMMENT '토큰 SHA-256',
  `user_id` int NOT NULL COMMENT '계정',
  `created_at` datetime DEFAULT NULL COMMENT '발급 시각',
  `expires_at` datetime NOT NULL COMMENT '만료 시각',
  PRIMARY KEY (`session_id`),
  UNIQUE KEY `token_hash` (`token_hash`),
  KEY `user_id` (`user_id`),
  CONSTRAINT `app_session_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `app_user` (`user_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='로그인 세션 (새로고침 유지용)';

CREATE TABLE `cad_file_archive` (
  `cad_id` int NOT NULL AUTO_INCREMENT,
  `part_code` int NOT NULL,
  `file_name` varchar(255) DEFAULT NULL COMMENT '파일 원본명',
  `file_type` varchar(20) DEFAULT NULL COMMENT '파일 확장자 (step, stp, stl)',
  `file_content` longblob COMMENT 'CAD 원본 바이너리 (15MB 제한)',
  `file_sha256` varchar(64) DEFAULT NULL COMMENT 'file_content 저장 시점의 SHA-256 (복원 검증 기준값)',
  PRIMARY KEY (`cad_id`),
  KEY `part_code` (`part_code`),
  CONSTRAINT `cad_file_archive_ibfk_1` FOREIGN KEY (`part_code`) REFERENCES `part` (`part_code`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='가공 대상 도면 원본 파일 아카이브 (STEP, STP, STL)';

CREATE TABLE `workplan` (
  `workplan_id` int NOT NULL AUTO_INCREMENT COMMENT 'Workplan 고유 번호 (1부터 자동 증가)',
  `part_code` int NOT NULL,
  `program_code` varchar(50) DEFAULT NULL COMMENT 'NC 프로그램 (TDMS CNC-ProgramName 의 가공 프로그램, 없으면 NC 첫머리)',
  `nc_hash` varchar(32) DEFAULT NULL COMMENT 'NC 원본 내용 MD5 앞 8자리 (같은 이름·다른 내용 구분용)',
  PRIMARY KEY (`workplan_id`),
  UNIQUE KEY `uq_workplan_identity` (`part_code`,`program_code`,`nc_hash`),
  CONSTRAINT `workplan_ibfk_1` FOREIGN KEY (`part_code`) REFERENCES `part` (`part_code`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='ISO14649 Workplan: 단일 NC 프로그램(코드) 단위의 정적 계획';

CREATE TABLE `job` (
  `job_id` int NOT NULL AUTO_INCREMENT COMMENT '가공 이력 고유 ID',
  `source_folder` varchar(255) DEFAULT NULL COMMENT '기존 폴더명 기반의 원본 식별자',
  `workplan_id` int NOT NULL,
  `work_id` varchar(50) NOT NULL COMMENT '작업 ID: 가공 시작 시각 YYMMDDHHMMSS (장비 XML WorkID 와 같은 규칙)',
  `machine_code` varchar(50) DEFAULT NULL COMMENT '장비 코드 (TDMS 파일명 앞부분, 예: DNM200)',
  `machine_ip` varchar(20) DEFAULT NULL COMMENT '장비 IP (장비 XML 에만 있다)',
  `start_time` datetime DEFAULT NULL COMMENT '가공 시작: 실행 사이클 시작 (TDMS CNC-ProgramMode, 한국 시간)',
  `end_time` datetime DEFAULT NULL COMMENT '가공 종료: 실행 사이클 끝 (TDMS, 한국 시간)',
  `cutting_seconds` double DEFAULT NULL COMMENT '절삭시간 (초): 절삭 G코드(G01~G03·고정 사이클) + 이송 + 주축인 시간',
  `moving_distance` double DEFAULT NULL COMMENT '총 이동거리 (mm): 실행 사이클 X·Y·Z 실제 이동 합 (공구 길이 보정 G43/G49 등 위치 표시 점프 제외)',
  `cutting_moving_distance` double DEFAULT NULL COMMENT '절삭 이동거리 (mm): NC 절삭 경로 길이 (NC 블록 대조가 맞을 때, 아니면 TDMS 실측)',
  `is_finish` tinyint(1) DEFAULT NULL COMMENT '프로그램 끝까지 실행 (M02/M30 또는 마지막 블록 근처, 근거는 machining_window)',
  `is_error` tinyint(1) DEFAULT NULL COMMENT '장비 에러 (장비 XML 에만 있다, 없으면 NULL)',
  `summary_source` varchar(10) DEFAULT NULL COMMENT '가공 요약 출처: TDMS(CNC 채널+NC 코드) / XML(예전 Job) / NULL(임시값)',
  `machining_type` varchar(100) DEFAULT NULL,
  `machining_window` json DEFAULT NULL COMMENT 'TDMS 실가공 구간 판별 결과 (구간/실행 사이클/완료 근거/NC 프로그램/이동거리에서 뺀 위치 점프/DAQ 시계 보정값)',
  `tool_conditions` json DEFAULT NULL COMMENT '런타임 공구 상태 (사용횟수, 오프셋 — 장비 XML 에만 있다)',
  PRIMARY KEY (`job_id`),
  UNIQUE KEY `source_folder` (`source_folder`),
  KEY `workplan_id` (`workplan_id`),
  CONSTRAINT `job_ibfk_1` FOREIGN KEY (`workplan_id`) REFERENCES `workplan` (`workplan_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='Workplan을 바탕으로 수행된 실제 1회성 가공 이력';

CREATE TABLE `workingstep` (
  `step_id` int NOT NULL AUTO_INCREMENT,
  `workplan_id` int NOT NULL,
  `tool_id` int DEFAULT NULL COMMENT '연결된 공구 ID',
  `operation_type` varchar(50) DEFAULT NULL COMMENT 'ISO 14649 가공 공정 (NC 파싱: bottom_and_side_rough_milling, plane_finish_milling, drilling 등)',
  `step_order` int NOT NULL COMMENT '가공 순서 (NC 에서 깎은 순서, 1부터)',
  `tool_number` int NOT NULL COMMENT '호출된 공구 번호 (예: 11, 15, 16, 17)',
  `xml_tool_code` varchar(50) DEFAULT NULL COMMENT '호출 공구 표준 표기 (T06 형태)',
  `feed_rate` float DEFAULT NULL COMMENT '가공 이송속도 (mm/min, NC코드 파싱)',
  `spindle_speed` float DEFAULT NULL COMMENT '스핀들 주축 회전수 (RPM, NC코드 파싱)',
  `depth_of_cut` float DEFAULT NULL COMMENT '축방향 절입 ap (mm, NC: 소재 격자에서 실제로 깎은 두께, 패스 중 가장 큰 값)',
  `radial_cutting_depth` float DEFAULT NULL COMMENT '반경 절입 ae (mm, 실제로 깎인 폭, 패스 중 가장 큰 값. 공구 지름을 모르면 NULL)',
  `pass_count` int DEFAULT NULL COMMENT '이 스텝의 절삭 패스 수 (절삭 없이 호출만 된 공구는 0)',
  `nc_line_start` int DEFAULT NULL COMMENT 'NC 시작 줄 번호 (이 스텝 첫 절삭 블록, NC 파일 첫 줄이 1)',
  `nc_line_end` int DEFAULT NULL COMMENT 'NC 끝 줄 번호 (이 스텝 마지막 절삭 블록)',
  `start_position` json DEFAULT NULL COMMENT '절삭 시작 위치 (공작물 좌표 mm, X·Y·Z: 첫 절삭 블록 직전, 모르는 축은 null)',
  `end_position` json DEFAULT NULL COMMENT '절삭 끝 위치 (공작물 좌표 mm, X·Y·Z: 마지막 절삭 블록 뒤)',
  `cutting_distance` double DEFAULT NULL COMMENT '절삭 경로 길이 (mm, NC: 이 스텝 패스들의 G01~G03·고정 사이클 이동 합)',
  `removed_volume` double DEFAULT NULL COMMENT '제거 체적 (mm³, 소재 격자 기준: 공작물 Z0 을 소재 윗면으로 봄)',
  `feature_no` int DEFAULT NULL COMMENT '가공 형상 번호 (Workplan 안에서 1부터, 같은 번호 = 같은 형상: 공구 지름으로 깎인 자리가 이어진 덩어리)',
  `feature_type` varchar(30) DEFAULT NULL COMMENT 'ISO 14649 가공 형상 추정 (slot / planar_face / pocket / round_hole / general)',
  `feature_geometry` json DEFAULT NULL COMMENT '가공 형상 크기 (mm: width·length·depth·floor_z·x·y, 근거 공구 지름 basis)',
  `strategy` varchar(30) DEFAULT NULL COMMENT '가공 전략 (unidirectional / bidirectional / contour / helical / circular, 드릴링은 NULL)',
  `toolpaths` json DEFAULT NULL COMMENT '패스별 경로 (ISO 14649 toolpath: NC 줄·시작/끝·Z·ap·ae·길이·체적 목록)',
  PRIMARY KEY (`step_id`),
  KEY `workplan_id` (`workplan_id`),
  KEY `tool_id` (`tool_id`),
  CONSTRAINT `workingstep_ibfk_1` FOREIGN KEY (`workplan_id`) REFERENCES `workplan` (`workplan_id`) ON DELETE CASCADE,
  CONSTRAINT `workingstep_ibfk_2` FOREIGN KEY (`tool_id`) REFERENCES `tool` (`tool_id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='ISO14649 Workingstep: Workplan 내의 개별 가공 단위 (가공 형상 · 공정(황삭/정삭)·전략 · 절삭조건 · 공구가 같은 이어진 절삭 패스)';

CREATE TABLE `workplan_file_archive` (
  `workplan_id` int NOT NULL,
  `nc_raw_path` varchar(1000) DEFAULT NULL COMMENT 'NC 원본 파일 경로 (RAW_DATA_ROOT 기준 상대경로)',
  `nc_file_content` longblob COMMENT 'NC 원본 바이너리 (최대 4GB LONGBLOB)',
  `nc_file_sha256` varchar(64) DEFAULT NULL COMMENT 'nc_file_content 저장 시점의 SHA-256 (복원 검증 기준값)',
  PRIMARY KEY (`workplan_id`),
  CONSTRAINT `workplan_file_archive_ibfk_1` FOREIGN KEY (`workplan_id`) REFERENCES `workplan` (`workplan_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='Workplan 관련 대용량 파일 경로 및 원본 아카이브';

CREATE TABLE `env_memo` (
  `env_id` int NOT NULL AUTO_INCREMENT,
  `job_id` int NOT NULL,
  `worker_name` varchar(50) DEFAULT NULL COMMENT '작업자',
  `temperature` float DEFAULT NULL COMMENT '온도 (℃, 수기 · 비어 있으면 가공 시각 외기 자동)',
  `humidity` float DEFAULT NULL COMMENT '습도 (%, 수기 · 비어 있으면 가공 시각 외기 자동)',
  `day_of_week` varchar(10) DEFAULT NULL COMMENT '요일 (job.start_time 에서 자동 계산, 영어)',
  `chip_shape` varchar(100) DEFAULT NULL COMMENT '칩 형태',
  `abnormal_noise` varchar(100) DEFAULT NULL COMMENT '이상 소음',
  `free_memo` text COMMENT '자유 메모',
  `weather` varchar(30) DEFAULT NULL COMMENT '날씨 (가공 시각 외기, 자동: 맑음/구름많음/흐림/비/눈 …)',
  `weather_source` varchar(100) DEFAULT NULL COMMENT '자동으로 채운 칸과 출처 (예: ''open-meteo:temperature,humidity,weather'')',
  `weather_time` datetime DEFAULT NULL COMMENT '자동 기록에 쓴 기준 정시 (KST). NULL 이면 아직 자동 기록 전',
  PRIMARY KEY (`env_id`),
  UNIQUE KEY `job_id` (`job_id`),
  CONSTRAINT `env_memo_ibfk_1` FOREIGN KEY (`job_id`) REFERENCES `job` (`job_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='작업자, 환경, 수기 메모 테이블';

CREATE TABLE `inspection` (
  `inspection_id` int NOT NULL AUTO_INCREMENT,
  `job_id` int NOT NULL,
  `dimension_tolerance` varchar(100) DEFAULT NULL COMMENT '치수 및 공차',
  `surface_roughness_ra` float DEFAULT NULL COMMENT '표면조도 Ra',
  `surface_roughness_rz` float DEFAULT NULL COMMENT '표면조도 Rz',
  `pass_fail` varchar(10) DEFAULT NULL COMMENT '합불 판정 (PASS/FAIL)',
  PRIMARY KEY (`inspection_id`),
  UNIQUE KEY `job_id` (`job_id`),
  CONSTRAINT `inspection_ibfk_1` FOREIGN KEY (`job_id`) REFERENCES `job` (`job_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='가공 완료 후 품질 측정 테이블';

CREATE TABLE `job_file_archive` (
  `job_id` int NOT NULL,
  `xml_file_content` longblob COMMENT 'XML 원본 바이너리 (최대 4GB LONGBLOB)',
  `xml_file_sha256` varchar(64) DEFAULT NULL COMMENT 'xml_file_content 저장 시점의 SHA-256 (복원 검증 기준값)',
  `tdms_raw_path` varchar(1000) DEFAULT NULL COMMENT 'TDMS 원본 파일 경로',
  `tdms_parquet_raw_path` varchar(1000) DEFAULT NULL COMMENT 'TDMS Time-domain Parquet 원본 경로',
  `tdms_fft_parquet_raw_path` varchar(1000) DEFAULT NULL COMMENT 'TDMS FFT Parquet 원본 경로',
  PRIMARY KEY (`job_id`),
  CONSTRAINT `job_file_archive_ibfk_1` FOREIGN KEY (`job_id`) REFERENCES `job` (`job_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='Job 원본 파일 아카이브 (TDMS 원본·Parquet 경로, 장비 XML 원본)';

CREATE TABLE `job_tool_assignment` (
  `job_id` int NOT NULL COMMENT '가공 이력',
  `tool_number` int NOT NULL COMMENT 'NC/XML 이 부른 공구 번호 (T6 -> 6, 공구 호출 전 구간은 0)',
  `tool_id` int DEFAULT NULL COMMENT '지정한 공구 마스터 행 (마스터 교체 뒤 스냅샷 제원으로 다시 연결)',
  `source` varchar(10) NOT NULL COMMENT 'MANUAL: 화면에서 지정·확인',
  `tool_snapshot` json DEFAULT NULL COMMENT '지정 시점 공구 제원 (공구 마스터 CSV 와 같은 글자 표기)',
  `assigned_by` varchar(50) DEFAULT NULL COMMENT '지정한 작업자',
  `assigned_at` datetime DEFAULT NULL COMMENT '지정 시각',
  PRIMARY KEY (`job_id`,`tool_number`),
  KEY `tool_id` (`tool_id`),
  CONSTRAINT `job_tool_assignment_ibfk_1` FOREIGN KEY (`job_id`) REFERENCES `job` (`job_id`) ON DELETE CASCADE,
  CONSTRAINT `job_tool_assignment_ibfk_2` FOREIGN KEY (`tool_id`) REFERENCES `tool` (`tool_id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='Job 별 T번호 -> 실제 사용 공구 (업로드 때 지정, 공구 마스터 교체와 무관하게 유지)';

CREATE TABLE `machine_log` (
  `log_id` int NOT NULL AUTO_INCREMENT,
  `job_id` int NOT NULL,
  `max_spindle_load` float DEFAULT NULL COMMENT '최대 스핀들 부하',
  `max_spindle_rpm` float DEFAULT NULL COMMENT '최대 스핀들 RPM',
  `max_feed_rate` float DEFAULT NULL COMMENT '최대 이송 속도(Feed Rate)',
  `avg_spindle_rpm` float DEFAULT NULL COMMENT '평균 스핀들 RPM',
  `alarm_count` int DEFAULT NULL COMMENT '알람 발생 횟수 (알 수 없으면 NULL)',
  `critical_alarm_msg` text COMMENT '주요 알람 메시지 (존재 시)',
  `stats_source` varchar(10) DEFAULT NULL COMMENT '최대·평균 값 출처: TDMS / LOG',
  `machine_indicators` json DEFAULT NULL COMMENT '장비 로그의 장비 계산값 요약 (열별 절삭 중 평균·최대·최소)',
  PRIMARY KEY (`log_id`),
  UNIQUE KEY `job_id` (`job_id`),
  CONSTRAINT `machine_log_ibfk_1` FOREIGN KEY (`job_id`) REFERENCES `job` (`job_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='가공 단위 장비 알람 및 로그 요약 테이블 (Job과 1:1)';

CREATE TABLE `surface_roughness` (
  `roughness_id` int NOT NULL AUTO_INCREMENT,
  `job_id` int NOT NULL,
  `measure_name` varchar(100) DEFAULT NULL COMMENT '측정 항목 또는 부위 이름 (예: Roughness_1)',
  `ra` float DEFAULT NULL COMMENT '산술평균거칠기 (Ra, μm)',
  `rq` float DEFAULT NULL COMMENT '제곱평균제곱근거칠기 (Rq, μm)',
  `rz` float DEFAULT NULL COMMENT '십점평균거칠기 (Rz, μm)',
  PRIMARY KEY (`roughness_id`),
  KEY `job_id` (`job_id`),
  CONSTRAINT `surface_roughness_ibfk_1` FOREIGN KEY (`job_id`) REFERENCES `job` (`job_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='표면조도 측정 결과 (1:N 측정 가능)';

CREATE TABLE `log_file_archive` (
  `log_id` int NOT NULL,
  `log_raw_path` varchar(1000) DEFAULT NULL COMMENT '원시 로그/CSV 원본 경로',
  PRIMARY KEY (`log_id`),
  CONSTRAINT `log_file_archive_ibfk_1` FOREIGN KEY (`log_id`) REFERENCES `machine_log` (`log_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='MachineLog 관련 파일 경로 아카이브 (로그/CSV)';

CREATE TABLE `surface_roughness_archive` (
  `roughness_id` int NOT NULL,
  `profile_parquet_raw_path` varchar(1000) DEFAULT NULL COMMENT '평가곡선 Parquet 원본 경로',
  PRIMARY KEY (`roughness_id`),
  CONSTRAINT `surface_roughness_archive_ibfk_1` FOREIGN KEY (`roughness_id`) REFERENCES `surface_roughness` (`roughness_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='표면조도 측정 결과 파일 경로 아카이브';
