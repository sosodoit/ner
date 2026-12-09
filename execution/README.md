#### NER 운영 노트북

올패스와 리뷰데이터의 실제 실행 노트북을 이 폴더에서 관리합니다. [전체 실행 안내](../analysis/docs/NER_전체검수_노트북_실행순서.md)에 단계별 설정과 완료·재개 조건이 있습니다.

각 노트북의 첫 코드 셀은 프로젝트 루트를 찾아 작업 디렉터리와 Python import 경로를 설정합니다. 저장 위치가 바뀌어도 `data/`, `outputs/`, `analysis/`, `.env`는 프로젝트 루트 기준입니다. 첫 설정 셀부터 실행하세요. 현재 장비의 데이터 경로와 회차별 운영 설정은 유지했습니다. 파일 이동이 리뷰 2차 설정 공통화나 후속 원본 범위 개선까지 완료했다는 의미는 아닙니다.

##### 올패스

1. [run_dbinsert.ipynb](run_dbinsert.ipynb): 원문 적재
2. [run_rule_pipeline_2.ipynb](run_rule_pipeline_2.ipynb): 룰 검출·계엄기사 추출
3. [run_rule_pipeline_3.ipynb](run_rule_pipeline_3.ipynb): 후처리
4. `run_dbinsert.ipynb` 2-1·2-2: 룰 적재
5. `run_rule_pipeline_3.ipynb`: 검수 대상 등록
6. [run_decision_2.ipynb](run_decision_2.ipynb): Decision·결과 정제
7. `run_dbinsert.ipynb` 3-2: Decision 적재
8. [run_response_2.ipynb](run_response_2.ipynb): Response 전체 실행
9. `run_dbinsert.ipynb` 4: Response 적재
10. [run_ner_cleanup.ipynb](run_ner_cleanup.ipynb): 자동 정제·검수화면 후속 처리
11. [run_ner_table.ipynb](run_ner_table.ipynb): 최종 집계

##### 리뷰데이터

리뷰 원본 버전과 화면에서 합산할 차수는 `src/config/source_versions.py`의
`REVIEW_VERSION_GROUPS`에서 관리합니다. `review_ner_tagged_1.1`은 실제 적재·처리에서는
독립된 원본이며, 조회 시 `review_ner_tagged_1`과 리뷰 1차로 묶습니다.
새 차수나 소규모 추가분도 이 설정에 등록합니다.

화면의 데이터 버전은 `올패스데이터 / 리뷰데이터 전체 / 리뷰데이터1차 /
리뷰데이터2차 / 리뷰데이터3차`로 선택합니다. 리뷰 전체·차수별 현황은 실제 원본 버전별
결과를 같은 DB 시점에서 계산한 뒤 합산합니다. 아직 적재하지 않은 버전은 건수에 더하지
않으며, 등록 데이터가 없는 차수는 0건 안내만 표시합니다. 버전 범위가 바뀌면 해당 범위의
집계가 필요합니다. 상태 테이블은 화면에 표시하지 않습니다.

룰·Decision 노트북의 `SOURCE_VERSION`과 이번 실행의 manifest 경로를 지정하세요.
manifest의 실행 버전 연결은 `register_review_manifest`로 해당 커널에 등록합니다.
다른 프로세스에서도 연결을 사용하려면 `REVIEW_MANIFEST_PATHS`에 manifest 경로를 등록합니다.
기존 실행 경로를 새 회차의 출력 경로로 재사용하지 않습니다.

기사 상태 기록은 `TRACK_ARTICLE_STATUS=False`가 기본입니다. 별도 승인 후
`src/postgresql/schema/ner_article_status.sql`을 DB에 반영하고 활성화합니다.
함수 호출은 `track_status=True`, 적재 CLI는 `--track-status`를 사용합니다.
상태 테이블 생성·과거 상태 반영·실제 처리 실행은 노트북 편집과 별도 작업입니다.
실행의 정상 종료만으로 상태를 완료하지 않고, 대상 결과의 DB 적재까지 완료돼야 합니다.

1. `run_dbinsert.ipynb`: 해당 회차 원문 적재
2. [run_review_rules.ipynb](run_review_rules.ipynb): 전체 룰 검출·후처리·적재·검증
3. [run_review_decision.ipynb](run_review_decision.ipynb): 1~6 등록·Decision → 7 정제 → 8 적재 → 7-1 Response 전체 실행
4. `run_dbinsert.ipynb` 4: manifest의 실제 경로로 Response 적재
5. `run_ner_cleanup.ipynb`·검수화면·`run_ner_table.ipynb`: 원본 범위 등 전체 실행 안내의 호환 조건을 해소한 뒤 실행

현재 준비 회차(2026-12-09)는 `run_review_decision.ipynb`의 리뷰 2차입니다.
manifest는 `review_ner_tagged_2/20261208_191642/manifest.json`이며,
후처리 파일·DB 대조 대상은 10개 언론사 293,655문장입니다.
처음 준비할 때 표시된 단계 `1 → 2 → 3 → 4 → 5`를 실행합니다.
이미 5번까지 완료한 커널은 기존 상태를 유지하고 아래 A/B 그룹 실행부터 이어갑니다.
6번은 실제 Decision API 호출, 7번은 `v3 결과 정제`입니다.
Decision 완료 후에는 아래의 `8번 적재 → 7-1번 A/B Response` 순서를 사용합니다.
`7-2 별도 표본`은 전체 운영 실행에서 제외합니다.
출력은 `outputs/decision_review_ner_tagged_2/run_v3_3_full_20261208_191642`이며 재개 시 유지합니다.

**A/B 커널별 실행**

| 커널 | 실행할 단계 | 5-1번 입력 | 언론사 | 문장 수 |
| --- | --- | --- | --- | ---: |
| 현재 커널(5번까지 완료) | `5-1 → 6 → 7` | `A` | 뉴스핌·디지털타임스·이투데이·부산일보·스포츠경향 | 147,009 |
| 별도 독립 커널 | `1 → 2 → 4 → 5-1 → 6 → 7` | `B` | 세계일보·노컷뉴스·서울신문·마이데일리·경기일보 | 146,646 |

5-1번 코드 셀의 입력창에서 커널마다 A 또는 B를 선택합니다. 선택값은 커널 메모리에 저장되므로
같은 노트북 파일의 설정값을 바꿔 저장할 필요가 없습니다. 원본 manifest와 전체 후보 표는 유지하며,
6번 Decision과 7번 정제만 선택 그룹의 언론사를 사용합니다. 두 커널에서 3번 등록을 반복하지 않습니다.
5-1번은 `RUN_REGISTER=False`, `BATCH_SIZE=100`, `MAX_WORKERS=4`로 설정합니다.
`RUN_API=True`일 때 6번에서 실제 호출하며, 7번은 `CLEAN_RESULTS=True`로 실행합니다.
같은 그룹의 동시 실행·정제는 DB 세션 잠금으로 차단합니다. 커널을 종료하면 잠금도 해제됩니다.
중단 후 새 커널에서 재개할 때는 `1 → 2 → 4 → 5-1(기존 그룹) → 6 → 7`이며,
같은 출력 경로와 `force=False`로 완료 문장을 건너뜁니다.

**Decision 완료 후 적재·Response A/B 실행**

1. 미해결 실패가 있으면 해당 그룹 커널에서 `6-1. 실패 문장만 재처리`를 실행하고 `7. v3 결과 정제`를 다시 실행합니다. 이미 완료된 문장은 재호출하지 않습니다. 준비 시점에는 디지털타임스 Boolean 응답 해석 실패 1건이 확인됐습니다.
2. 한 커널에서만 `8. Decision 결과 테이블 적재` 아래의 `LOAD_DECISION_RESULTS=True` 셀과 이어지는 적재 셀을 실행합니다. **전체 10개 언론사**를 두 테이블에 적재합니다. 293,655문장의 원결과·정제 키/선정 플래그를 먼저 대조하므로 누락이 있으면 DB 쓰기 전에 중단합니다. 적재 후에도 파일과 두 테이블의 키·플래그를 대조합니다.
3. 적재·대조 완료 후 두 독립 커널에서 아래 `7-1` 코드 셀을 각각 실행합니다. 노트북 배치상 7-1이 8보다 앞에 있지만 **실행은 8 → 7-1 순서**입니다.

| 노트북 | Response 기본 그룹 | 실행 셀 |
| --- | --- | --- |
| `run_review_decision.ipynb` | `RESPONSE_GROUP="A"` | `7-1. 리뷰 2차 Response 전체 실행 — A 그룹` |
| `run_review_decision_임시.ipynb` | `RESPONSE_GROUP="B"` | `7-1. 리뷰 2차 Response 전체 실행 — B 그룹` |

8번과 7-1번은 각각 경로·manifest를 직접 불러오므로 새 커널에서도 해당 셀만 실행할 수 있습니다.
Response는 `RUN_RESPONSE=True`, `provider="OPENAI"`, `mode="batch"`, `RESPONSE_BATCH_SIZE=500`, `force=False`입니다.
모델은 `.env`의 `MODEL_NAME`을 사용하며 기존 1차·1.1차와 같은 실행 방식입니다.
각 커널은 자기 그룹의 5개 언론사만 순차 처리하고, 언론사 하나씩 원문·문맥을 구성하여 메모리를 사용합니다.
선택 그룹 전체의 Decision 완료·DB 적재 대조가 통과해야 첫 API 요청을 시작합니다.
동일 그룹의 중복 실행은 차단하며 반대 그룹의 결과 파일·SQLite와는 경로가 분리됩니다.
중단되면 공급자·모델·출력 경로를 유지해 같은 7-1 셀을 다시 실행합니다. 기존 서버 배치를 회수하고 완료 기사는 건너뜁니다.
Response 산출물은 `<Decision OUTPUT_ROOT>/response/<실행 버전>/reports/<언론사>/`에 저장됩니다.

과거 노트북과 사본은 [temp/legacy](../temp/legacy/README.md)에 보관했습니다. 운영 노트북은 DB 쓰기와 유료 API 호출을 포함하므로 Run All 대신 안내된 단계와 해당 회차 설정을 사용합니다.
