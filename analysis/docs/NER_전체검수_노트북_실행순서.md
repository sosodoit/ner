# 올패스·리뷰데이터 전체 검수 노트북 실행 순서

작성일: 2026-12-06. 저장된 노트북과 호출 모듈을 확인한 운영 실행 안내다. 문서와 노트북 경로 정리 과정에서 DB 적재·정제 저장·API 호출은 실행하지 않았다.

**올패스는 기존 후보 기반 경로, 리뷰데이터는 전체 문장을 보존하는 manifest 기반 경로를 사용한다.** 리뷰 2차도 리뷰 전용 경로를 사용하되 아래의 회차 설정과 후속 단계의 호환 조건을 먼저 맞춘다. 현재 노트북을 아무 수정 없이 Run All 하는 방식은 지원되지 않는다.

이 문서의 번호는 노트북에 표시된 단계 제목이다. JSON 내부의 셀 인덱스와 다르다. 운영 노트북은 `C:\work\ner\execution`에 있다. 첫 코드 셀이 프로젝트 루트를 찾아 작업 디렉터리와 Python import 경로를 맞춘다. 작업 폴더를 루트 또는 execution으로 열어 실행할 수 있으며, 작업 단위가 바뀌면 커널을 재시작해 이전 실행의 변수·함수가 남지 않게 한다.

## 1. 두 경로의 실행 순서

### 올패스: 기존 운영 경로

| 순서 | 노트북·실행 구간 | 주요 입력 → 산출물 |
| --- | --- | --- |
| 1 | [run_dbinsert.ipynb](../../execution/run_dbinsert.ipynb)의 `1. ner_documents` | `data/org/all_pass_ner_tagged_5/*.json` → `ner_documents` |
| 2 | [run_rule_pipeline_2.ipynb](../../execution/run_rule_pipeline_2.ipynb)의 `press_list` 이후 전체 언론사 룰 검출, `계엄기사추출` | 원본 → 언론사별 룰 PKL·후보 CSV·계엄기사 전체 문장 CSV |
| 3 | [run_rule_pipeline_3.ipynb](../../execution/run_rule_pipeline_3.ipynb)의 `후처리 대상` | 후보 CSV → `all_pass_ner_tagged_5_postprocessed/<검수버전>.csv` |
| 4 | `run_dbinsert.ipynb`의 `2-1`, `2-2` | 원후보·후처리 CSV → `ner_rule_results_2`, `ner_rule_results_3` |
| 5 | `run_rule_pipeline_3.ipynb`의 `검수 관리 테이블 적재` | 룰 후보·계엄기사 → `ner_human_review` |
| 6 | [run_decision_2.ipynb](../../execution/run_decision_2.ipynb)의 대상 확인·비용 추정·언론사별 배치·결과 검증·`Decision 결과 정제` | DB `LLM검수` → `results.jsonl` → `results_cleaned.jsonl` |
| 7 | `run_dbinsert.ipynb`의 `3-2. ner_decision_results` | 정제 파일 → `ner_decision_results` |
| 8 | [run_response_2.ipynb](../../execution/run_response_2.ipynb)의 대상 추출·기사 구성·전체 기사 실행 | Decision 선정 문장 + 기사 문맥 → Response 결과 |
| 9 | `run_dbinsert.ipynb`의 `4. Response 결과 적재` | 실행별 Parquet → `ner_runs` → `ner_reviews` |
| 10 | [run_ner_cleanup.ipynb](../../execution/run_ner_cleanup.ipynb)의 `기존 검수대상`, 이어서 `검수대상 밖` | 자동 정제·보류 사유 → 기존·추가 검수 테이블 |
| 11 | [검수화면](../../src/ner_review_app/pages/1_ner.py)에서 미완료·보류·계엄기사 검수 | 최종 수정문·검수 상태 저장 |
| 12 | [run_ner_table.ipynb](../../execution/run_ner_table.ipynb)의 `전체 데이터 개체명 목록 테이블 생성` | 완료 수정문을 반영한 개체명 빈도·위치 테이블 |

이 표는 기존 올패스 운영 경로를 설명한다. 새 회차를 이 경로로 재생성하면 후보 범위와 룰 기준에 따라 결과가 달라질 수 있으므로 과거 실행 결과와 혼용하지 않는다. 이미 완료한 올패스 전체 파이프라인을 다시 실행하라는 의미는 아니다.

### 리뷰데이터: 1차·이후 회차의 운영 경로

| 순서 | 노트북·실행 구간 | 주요 입력 → 산출물 |
| --- | --- | --- |
| 1 | `run_dbinsert.ipynb`의 설정 + `1. ner_documents` | 해당 회차 JSON → 원본 버전으로 원문 적재 |
| 2 | [run_review_rules.ipynb](../../execution/run_review_rules.ipynb)의 `1 → 2 → 3 → 4 → 5 → 6 → 7` | 전체 룰 검출·후처리·`_2`·`_3` 적재·검증·manifest 확정 |
| 3 | [run_review_decision.ipynb](../../execution/run_review_decision.ipynb)의 `1 → 2 → 3 → 4 → 5 → 6` | 해당 manifest의 검수 대상 등록·검증 → Decision 전체 실행 |
| 4 | 같은 노트북의 `7. v3 결과 정제` | `results.jsonl` → `results_cleaned.jsonl` |
| 5 | 같은 노트북의 `8. Decision 결과 테이블 적재` | 정제 전체 행 → `ner_llm_decision`, `ner_decision_results` |
| 6 | 같은 노트북의 `7-1. 선정 문장 Response 테스트`를 전체 실행 설정으로 사용 | 선정 문장이 있는 전체 기사 → Response 결과 |
| 7 | `run_dbinsert.ipynb`의 `4. Response 결과 적재`를 리뷰 경로에 맞게 지정 | 실행별 Parquet → `ner_runs` → `ner_reviews` |
| 8 | `run_ner_cleanup.ipynb` 및 검수화면 | 해당 회차의 기존 대상·대상 밖 정제, 미완료·보류 검수 |
| 9 | `run_ner_table.ipynb` 및 최종 결과 대조 | 해당 회차의 최종 수정문·개체명 집계 |

**리뷰의 8·9번은 현재 코드의 올패스 전용 조건을 해소한 뒤 실행한다.** 세부 수정 요건은 6절에 있다. 현재 상태에서 리뷰 원본 이름만 바꾸면 끝나는 단계가 아니다.

리뷰 룰 처리에는 `run_rule_pipeline_2/3.ipynb`와 `run_dbinsert.ipynb`의 `2-1·2-2`를 추가 실행하지 않는다. `run_review_rules.ipynb`가 검출부터 적재까지 수행한다. 리뷰 Decision에는 `run_decision_2.ipynb`의 과거 정제를 적용하지 않는다.

## 2. 실행 전에 고정할 버전과 경로

| 구분 | 의미 | 리뷰 1차 실제 값 | 다음 회차 원칙 |
| --- | --- | --- | --- |
| 원본 버전 | JSON 폴더·`ner_documents.data_version` | `review_ner_tagged_1` | 새 회차 고유 이름. `review_ner_tagged_2`는 실제 폴더가 이 이름일 때 사용 |
| 룰 실행 폴더 | 검출 한 회차와 manifest의 위치 | `data/filter/rule_detect_data/review_ner_tagged_1/20261204_155423` | 새 원본 폴더 아래 새 실행 시각으로 생성 |
| 언론사별 검수 버전 | `_2`, `_3`, `ner_human_review`, Decision·Response의 `data_version` | `20261204_155423_강원일보` 등 | manifest의 `presses[].data_version`을 그대로 사용 |
| Decision 실행 ID | 한 Decision 실행의 `run_id`·출력 루트 이름 | `run_v3_3_gate3_full_20261204_155423` | 회차·룰 실행을 식별하는 새 고유 이름 |
| Response 실행 ID | `ner_runs`, `ner_reviews`의 `run_id` | 현 7-1번은 출력 루트의 마지막 폴더명 | Decision 실행 ID와 구분. 중단 재개 시 유지 |

원본 버전과 언론사별 검수 버전은 서로 대체할 수 없다. manifest를 다음 단계에 전달하며, 최신 폴더 자동 검색으로 선택하지 않는다.

[src/config/source_versions.py](../../src/config/source_versions.py)에는 현재 올패스와 리뷰 1차만 등록되어 있다. 다음 회차는 다음을 등록해야 한다.

1. `SOURCE_LABELS`: 새 원본 버전과 표시 이름.
2. `DERIVED_SOURCE_VERSIONS`: manifest의 모든 검수 버전 → 새 원본 버전.
3. 원문과 검수 결과가 같은 회차로 연결되는지 확인. `ner_reviews` 적재는 이 매핑으로 `source_data_version`을 구한다.

`VISIBLE_SOURCE_VERSION`은 현재 올패스 기본 공개 범위다. 새 회차 등록과 별개이며, 단순히 이 값을 리뷰로 바꿔 기존 올패스 기본 범위를 교체하지 않는다. 화면의 선택 원본에 따른 조회 처리가 필요하다.

## 3. 올패스 실제 실행 시 설정

### 3-1. 원문·룰·검수 대상

- `run_dbinsert.ipynb`: `DATA_VERSION='all_pass_ner_tagged_5'`, `DOCUMENT_ROOT=data/org/all_pass_ner_tagged_5`. `1. ner_documents`의 동일 적재 루프가 두 개 있으므로 한 루프만 실행한다. 테이블 전체 초기화는 사용하지 않는다.
- `run_rule_pipeline_2.ipynb`: 앞부분의 재태깅 교체·삭제 ID 처리는 과거 데이터 준비 작업이다. 확정된 `_5`를 처리할 때는 `press_list` 이후의 전체 언론사 검출 구간을 사용한다. 원본 전체 기사에 적용하며 기사 수 제한을 두지 않는다. `CLEANED_INPUT_DIR`는 파일 정제를 적용한 새 입력을 사용하는 경우에만 지정한다.
- 참조 사전 PKL이 최신 Excel과 일치해야 한다. 필요하면 `src.data_processing.rule_pipeline.make_refer_data()`로 갱신한다. 이 함수는 공용 참조 PKL을 갱신하므로 같은 사전을 쓰는 다른 실행과 동시에 변경하지 않는다.
- 룰 검출 출력과 계엄기사 추출 출력을 기록한다. 기존 올패스 후보는 유효 룰 외에 `EXT_E001` 조건을 사용하므로 리뷰의 전체 문장 분류와 대상 범위가 다르다.
- `run_rule_pipeline_3.ipynb` 첫 셀은 하위 폴더를 재귀 검색한다. 운영에서는 이번에 사용할 `results_files`·`summary_files`를 명시적인 실행 목록으로 좁혀 다른 회차 후보를 섞지 않는다.
- `run_dbinsert.ipynb`의 `2-1`은 기본적으로 언론사별 최신 폴더를 선택한다. 실행 기록에 적은 정확한 폴더를 지정한다. `2-2`는 해당 후처리 폴더만 사용한다. `RESET_RULE_RESULTS_2/3=False`를 유지한다.
- `run_rule_pipeline_3.ipynb`의 등록 함수는 버전 인자 없이 전체를 읽는다. 실제 적재에서는 해당 회차 버전을 명시해 호출한다. 계엄기사 등록은 해당 올패스 계엄 CSV를 사용하며, 리뷰 전체 결과 등록과 섞지 않는다.

### 3-2. Decision·Response

- `run_decision_2.ipynb`: 해당 올패스 검수 버전과 언론사를 지정한다. `press_listt=press_list[:1]`은 한 언론사만 실행하므로, 전체 운영에서는 실제 대상 언론사 목록으로 바꾼다. 버전이 여러 개면 `DATA_VERSION`을 명시하고 언론사별로 실행한다.
- `RUN_API=True`, 기사·문장 제한 없이 실행한다. 출력 폴더는 첫 실행에 고정하고 재개 시 그대로 사용한다. 완료·실패·대기·중복·파싱 검증을 마친 뒤 `Decision 결과 정제`를 실행한다.
- 정제 셀은 별도의 `DECISION_ROOT`를 정의한다. API 실행 폴더와 동일하게 맞춘다. `run_dbinsert.ipynb`의 `3-2`도 같은 정제 폴더를 지정하고 `LOAD_LIMIT_DECISION_RESULTS=None`, `LOAD_OFFSET_DECISION_RESULTS=0`, `RESET_NER_DECISION_RESULTS=False`로 적재한다.
- `run_response_2.ipynb`: `CURRENT_PRESS`와 조회 SQL의 `data_version`을 해당 실행으로 한정한다. 기본 조회는 여러 버전을 포함할 수 있으므로 언론사만 제한해서 실행하지 않는다. 원문 조인도 `ner_documents.data_version='all_pass_ner_tagged_5'`로 한정한다.
- `COMPLETE_TITLE_VERSIONS`는 해당 원본의 제목 처리 방식이 검증된 버전만 넣는다. 기존 t8 설정은 빈 집합이다. 새 데이터라는 이유만으로 임의 변경하지 않는다.
- 실제 실행은 `RUN_TEST=False`, `FORCE=False`, 고유 `RUN_LABEL`로 전체 기사 실행 셀을 사용한다. `TEST_LIMIT`·`test_ids`는 전체 기사 실행에 사용하지 않는다. 실행 셀의 `DATA_VERSION`과 `CURRENT_PRESS`가 같은 단위인지 확인한다.
- 완료한 실행의 실제 `run_dir`와 언론사를 `run_dbinsert.ipynb`의 4번에 지정한다. `ner_runs`를 먼저 적재하고 `ner_reviews`를 적재한다.

## 4. 리뷰 2차에도 적용할 실제 실행 절차

### 4-1. 원본 전량 적재

`run_dbinsert.ipynb` 설정에서 해당 회차의 실제 원본 이름을 `DATA_VERSION`으로 지정한다. 예를 들어 실제 입고 폴더가 `data/org/review_ner_tagged_2`이면 `DATA_VERSION='review_ner_tagged_2'`다.

설정·모듈 import와 `1. ner_documents`의 적재 루프 하나만 실행한다. 원본별 언론사 목록·기사 수·고유 문장 수를 확인해 다음 단계의 기대값으로 기록한다. 적재 시 여섯 NER 태그의 `REVIEW_` 접두어는 정규화되며, JSON 자체를 덮어쓰지 않는다. 이후 룰 결과의 본문 대조도 같은 정규화 기준을 사용한다.

### 4-2. 전체 룰 검출·분류·적재

`run_review_rules.ipynb`에서 다음을 새 회차에 맞춘다.

| 설정·고정값 | 운영 값 |
| --- | --- |
| `SOURCE_VERSION` | 새 회차 원본 버전 |
| `INPUT_DIR`, `OUTPUT_ROOT` | 위 원본 버전에서 파생된 경로 |
| `expected_sentences` | 새 회차의 언론사별 실제 고유 문장 수. 1차 5개 언론사 수치를 재사용하지 않음 |
| `RUN_DIR` | 최초 검출에 새 폴더를 만들고 그 경로를 기록 |
| `RUN_DETECTION` | 신규 전체 검출 시 `True` |
| `LOAD_RESULTS_2`, `LOAD_RESULTS_3`, `VERIFY_DATABASE` | 모두 `True` |
| `CHUNK_SIZE`, `INSERT_CHUNK_SIZE` | 기사·DB 처리 청크 크기. 전체 대상 제한이 아님 |

표시 단계 `1 → 2 → 3 → 4 → 5 → 6 → 7`을 실행한다. 2번에는 실제로 `make_refer_data()` 호출 셀이 있으므로 “공용 PKL을 덮어쓰지 않는다”는 설명과 달리 공용 참조 PKL이 갱신된다. 실행 시점의 Excel과 PKL을 일치시키고 같은 실행 중에는 사전을 바꾸지 않는다.

다음 조건을 모두 확인한 뒤 manifest를 확정한다.

- `manifest.complete=True`, `source_data_version`이 새 회차 원본과 일치.
- 입력 파일 목록과 기대 언론사 목록 일치, 언론사별 문장 수 일치, 원본 SHA-256 일치.
- `_2`, `_3`의 행 수는 manifest의 `rows`, 고유 `(doc_id, sentence_id)` 수는 `sentences`와 일치. 개체가 여러 개인 문장은 여러 행이므로 행 수와 문장 수를 혼동하지 않는다.
- `_3`의 기사·문장 ID와 본문이 해당 원본 버전의 `ner_documents`와 일치.
- 계엄기사의 모든 문장, 개체 없는 문장, 유효 룰 없는 문장도 결과에서 보존.

분류 정책은 계엄기사 전체 문장=`휴먼검수`, 일반기사의 유효 `EXT_E003` 계열만 적중=`일괄처리`, 다른 유효 룰 포함=`LLM검수`다. 일반기사에서 유효 룰이 없으면 `_3`에 보존하되 검수 대상에서는 제외한다. 검수 대상 여부는 `_3.review_candidate`로 결정한다.

검출이 실패해 manifest가 미완료이면 새 `RUN_DIR`에서 다시 검출한다. 검출 완료 후 DB 적재만 재개할 때는 기존 `RUN_DIR`를 직접 지정하고 `RUN_DETECTION=False`로 둔다.

### 4-3. 검수 대상 등록·Decision 전량 실행

`run_review_decision.ipynb`의 회차를 전환할 때 다음 항목을 **한 묶음으로 변경**한다.
2026-12-09에는 리뷰 2차(`20261208_191642`)로 준비했으며, 후처리 파일과 DB를 대조한 대상은
휴먼검수 140,337 + 일괄처리 40,219 + LLM검수 113,099 = 293,655문장이다.
현재 실행 경로와 단계는 [운영 노트북 README](../../execution/README.md)의 현재 준비 회차를 따른다.

| 현재 항목 | 다음 회차 처리 |
| --- | --- |
| `MANIFEST_PATH` | 4-2에서 확정한 manifest의 정확한 경로 |
| `source_data_version == 'review_ner_tagged_1'` 검증 | 새 원본 버전과 대조 |
| `len(presses)==5`, 총 `845427` 검증 | 새 원본의 확정 언론사 수·전체 문장 수로 변경 |
| 2번 SQL의 `source_data_version='review_ner_tagged_1'` | 새 원본으로 변경. 가능하면 SQL 인자로 전달 |
| `EXPECTED_COUNTS` | 새 룰 산출물의 후보 고유 문장을 검수방식별 집계해 확정. 1차 `35200/7355/25344` 재사용 금지 |
| `SAMPLE_MODE` | `"full"` |
| `LIMIT_PER_PRESS` | `None` |
| `run_folder['full']`, `OUTPUT_ROOT` | 새 회차 전용 Decision 실행 경로로 고정 |
| `BASELINE_ROOT` | full에서는 비교 자료 불필요. 현재 코드가 이 경로의 부모에서 출력 루트를 만들므로 최종 `OUTPUT_ROOT`가 새 회차 경로인지 확인 |
| `RUN_REGISTER` | 신규 대상 등록 시 `True`. 등록 완료 후 재개에서는 `False` |
| `RUN_API` | 실제 Decision 전량 실행 시 `True` |
| `INCLUDE_CONTEXT`, `CLEAN_RESULTS` | `True` |
| `LOAD_DECISION_RESULTS` | 정제 검증 전 `False`, 적재 단계에서 `True` |

실행 순서는 `1 → 2 → 3 → 4 → 5 → 6`이다. 원본 버전과 모든 파생 검수 버전의 연결을 `source_versions.py`에 등록한다. `versions`는 manifest에서 읽은 목록만 사용한다.

`EXPECTED_COUNTS`는 단순히 assertion을 없애거나 현재 DB 조회값을 그대로 대입해 통과시키지 않는다. 검증된 후처리 파일과 `_3`의 후보 고유 문장 수를 대조한 뒤 운영 기대값으로 고정한다. 유형이 없는 회차는 0건 처리 기준도 맞춘다. 등록 검증 시에는 합계뿐 아니라 언론사·검수방식별 건수가 같은지 확인한다.

등록에는 `insert_ner_human_review(data_version=..., full_results=True)`를 사용한다. 같은 키의 기존 담당자·수정문·완료 상태는 덮어쓰지 않는다. 세 검수방식을 모두 Decision 입력에 포함하며 기존 `review_method`를 재분류하지 않는다.

재개 시 `OUTPUT_ROOT`를 유지하고 `force=False`를 유지한다. 완료 문장은 재호출하지 않는다. 언론사별 `summary.json`, `results.jsonl`, `failures.jsonl`, `execution.log.jsonl`을 대조해 다음을 확인한다.

- 원래 등록 대상 키와 실제 결과 키 집합이 일치하며 중복·누락이 없음.
- `completed`와 결과 행 수·완료 로그 수가 일치하고 실패·대기·미처리 0건.
- 실행 ID·검수 버전·언론사·프롬프트 버전·완료 상태 일치, JSON 파싱 오류 없음.
- v3.3 결과의 `response_check`, 확률 구조, `response_gate` 존재와 선정 플래그·사유 확인.

Decision의 출력 토큰이 0이라는 사실만으로 실패로 판단하지 않는다.

### 4-4. Decision 정제·DB 적재

`7. v3 결과 정제`를 실행한다. 현재 [selection.py](../../src/ner_review/decision/selection.py)의 `make_cleaned_row`를 사용하며 API 원결과는 보존한다. 결과에 `response_gate`가 있으면 저장된 게이트 판정을 그대로 사용한다. 정제 함수를 다시 실행하는 것만으로 새 정책을 재적용하는 것은 아니다.

원결과와 정제 결과의 행 수·키 집합, `review_candidate` 집계, 원본·언론사·실행 ID를 확인한 뒤 `LOAD_DECISION_RESULTS=True`로 바꾸고 **8번**을 실행한다. 두 테이블 모두 선정 제외 문장을 포함한 전체 Decision 결과를 적재한다.

- `ner_llm_decision`: 실행별 상세 판정·확률·선정 사유·원문 근거.
- `ner_decision_results`: 조회용 확률·의심 수준·Response 선정 여부. 같은 검수 버전·문장 키는 최신 적재 결과로 갱신된다.

8번의 반환 건수 일치만으로 검증을 끝내지 않는다. 해당 실행·버전별 DB 건수와 선정 문장 수, 두 테이블의 대상 키별 선정 플래그가 정제 파일과 같은지 대조한다. 두 테이블 적재는 별도 연결에서 수행되므로 하나만 성공하면 같은 파일로 재적재하고 다시 검증한다.

이 단계는 `ner_human_review`의 수정문·담당자·검수 상태를 변경하지 않는다. `decision_type='normal'`이어도 경계 신호·불확실성 때문에 Response 대상일 수 있다. 이후 선정은 `review_candidate`를 사용한다.

### 4-5. Response 전체 실행

2026-12-09 준비본의 셀 제목은 `7-1. 리뷰 2차 Response 전체 실행 — A/B 그룹`이다.
`run_review_decision.ipynb`는 A, `run_review_decision_임시.ipynb`는 B를 기본 선택한다.
**테스트·재시험·validation 셀은 실행 경로에서 제외한다.** `VALIDATION_SAMPLE=False`인 전체 설정을 사용하고,
7번 정제와 8번 적재·키/선정 플래그 대조가 완료된 뒤 실행한다.

현재 운영 설정은 `RUN_RESPONSE=True`, `provider='OPENAI'`, `mode='batch'`, `RESPONSE_BATCH_SIZE=500`이며,
모델은 실제 운영 환경의 `MODEL_NAME`이다. 1차·1.1차와 같은 OpenAI Batch 방식으로 기사당 한 요청을 보낸다.
각 독립 커널은 자기 그룹 5개 언론사만 처리하며, 선택 그룹 안에서는 기사 수 제한 없이 선정된 전체 기사를 사용한다.
배치 크기는 처리 단위이며 대상 축소 기준이 아니다. 상세 실행 순서는 [운영 README](../../execution/README.md)를 따른다.

입력은 `results_cleaned.jsonl`과 해당 원본 JSON에서 구성한다. 현재 준비본은 첫 API 호출 전에 선택 그룹의
원결과·정제 완료와 두 Decision 테이블의 문장 키/선정 플래그를 파일과 대조하므로 8번 적재가 선행되어야 한다.
`run_response_2.ipynb`의 과거 SQL을 그대로 재사용하지 않는다.

입력 구성 시 다음을 확인한다.

- 선정 문장의 원문·기사/문장 키가 해당 회차 JSON과 정확히 일치.
- 같은 기사의 비선정 문장은 문맥으로 포함되며 정밀 검수 대상으로 표시되지 않음.
- `complete_titles=True`, 원결과의 `existing_entities`와 유효 룰 근거를 전달.
- 모든 manifest 언론사의 선정 기사·문장 수가 로그에 출력되며 제한 없이 구성됨.

현 코드의 기본 출력은 다음과 같다.

```text
<Decision OUTPUT_ROOT>/response/<검수버전>/
  ner_runs.parquet
  reports/<언론사>/
    summary.json
    results.jsonl
    reviews.jsonl
    failures.jsonl
    ner_reviews.parquet
```

Response 출력 루트 이름이 실행 ID가 된다. **현재 기본 이름인 `<검수버전>`은 기존 정제·검수화면의 실행 ID 파싱과 맞지 않는다.** 6절의 호환 처리를 먼저 결정한다. 운영 이름을 바꾸려면 첫 API 실행 전에 지정하고, 실행 후 폴더 이름만 변경해서 맞추지 않는다.

완료한 기사 수와 실패 0건뿐 아니라 선정 문장·개체가 결과에 모두 대응하는지도 확인한다. 후처리에서 `target_span does not match entity_id` 등의 경고로 검수 행이 제외될 수 있어 기사 성공만으로 판정 결과가 완전하다고 볼 수 없다. 실패·누락·제외 행은 원인 해결 후 같은 실행을 재개하거나 별도 재처리 실행으로 추적한다.

선정 제외는 자동 검수 완료나 원문 무오류의 확정이 아니다. 기존 휴먼검수·일괄처리 대상은 그대로 유지한다.

### 4-6. Response DB 적재

`run_dbinsert.ipynb`의 4번에서 언론사 이름을 부모 폴더명으로 추출하는 코드는 리뷰 기본 경로에 맞지 않는다. 경로와 언론사를 manifest에서 명시적으로 지정한다. 기본 Response 출력 경로를 사용했다면 다음 형태로 적재한다.

```python
from src.postgresql.insert import ner_runs, ner_reviews

for item in manifest['presses']:
    press = item['publisher']
    version = item['data_version']
    run_dir = OUTPUT_ROOT / 'response' / version
    run_file = run_dir / 'ner_runs.parquet'
    review_file = run_dir / 'reports' / press / 'ner_reviews.parquet'
    assert run_file.is_file() and review_file.is_file()
    run_count = ner_runs.insert_ner_runs(run_file)
    review_count = ner_reviews.insert_ner_reviews(review_file)
    print(press, version, run_count, review_count)
```

`manifest`와 `OUTPUT_ROOT`는 해당 Response 실행에 대응하는 값을 읽어 사용한다. Response 출력 이름을 바꿨다면 위 코드의 `run_dir`도 실제 고정 경로로 바꾼다.

`ner_runs`는 실행 단위, `ner_reviews`는 주로 개체·문맥 결과 단위이므로 Decision 문장 수와 검수 결과 행 수가 같을 필요는 없다. 저장된 Parquet와 DB의 실행별 키·건수·원본 버전을 대조한다.

## 5. 리뷰 1차의 현재 위치

기준 폴더:

```text
outputs/decision_review_ner_tagged_1/run_v3_3_gate3_full_20261204_155423
```

| 언론사 | Decision 결과 | Response 대상 문장 | 선정 제외 문장 | Response 대상 기사 |
| --- | ---: | ---: | ---: | ---: |
| 강원일보 | 10,205 | 7,654 | 2,551 | 3,275 |
| 경향신문 | 36,070 | 24,472 | 11,598 | 6,613 |
| 스포츠투데이 | 5,934 | 4,965 | 969 | 3,364 |
| 일간투데이 | 8,417 | 7,076 | 1,341 | 3,958 |
| 충청일보 | 7,273 | 6,222 | 1,051 | 3,634 |
| 합계 | 67,899 | 50,389 | 17,510 | 20,844 |

위 수치는 2026-12-06 원결과에 저장된 `response_gate`의 집계다. 결과는 완료됐으며 중복·실행 정보 이상·게이트 누락은 없었다. summary의 실패·대기·미처리는 0건이다. 확인 시점의 폴더에는 `results_cleaned.jsonl`과 Response 결과가 없었다. DB 기존 적재 여부는 조회하지 않았다.

1차의 다음 실행은 설정을 full·기존 OUTPUT_ROOT로 고정하고 `RUN_REGISTER=False`, `RUN_API=False`로 둔 뒤 **7번 정제 → 8번 적재 → 7-1번 Response 전체 실행 → Response 검증·적재**다. 2번·4번의 읽기 전용 대조로 대상 범위를 재확인한다. 과거 50문장 비교·7-2 validation은 이 경로에서 제외한다.

## 6. 리뷰 후속 단계를 실행하기 위한 호환 조건

아래는 폴더 이동과 별개로 현재 코드에 남아 있는 리뷰 후속 운영 제약이다. 경로 초기화·참조 위치는 수정했지만 원본 범위와 회차별 실행 정책은 변경하지 않았다. 리뷰 2차를 포함한 전체 단계의 공통 실행에는 이 조건을 해소해야 한다.

| 대상 | 현재 제약 | 실행 전 필요한 처리 |
| --- | --- | --- |
| `run_review_rules.ipynb` | 1차 원본 이름·언론사별 건수 고정 | 새 회차 원본과 확정 건수로 변경 |
| `run_review_decision.ipynb` | manifest·원본 이름·5개사·845427문장·분류 건수·출력 이름 고정 | 4-3의 목록을 함께 변경. 이후 manifest와 회차 설정을 한곳에서 참조하도록 통일 가능 |
| `source_versions.py` | 원본·파생 버전 연결은 현재 두 원본만 등록 | 새 회차의 모든 파생 버전 추가 |
| `run_dbinsert.ipynb` 4번 | 부모 폴더 이름으로 언론사 추출 | manifest에서 언론사·실행 루트를 명시 |
| `press_cleanup.py`, `review_targets.py` | `split_part(run_id,'_',7)`로 언론사 판정 | 구조화된 원본·언론사 연결로 판정하도록 변경하거나 첫 Response부터 기존과 호환되는 실행 이름 사용 |
| `review_targets.py`와 검수화면 | 공통 CTE에 올패스 원본 공개 범위가 포함됨 | 선택한 원본을 CTE에 적용. 리뷰가 대상 0건으로 잘못 조회되지 않는지 확인 |
| `cleanup_db.review_versions()` | 폴더 바로 아래의 `<YYYYMMDD_HHMMSS_언론사>.csv` 이름으로 검수 버전 검색 | 리뷰 manifest를 읽도록 변경하거나, 같은 이름으로 후처리 CSV를 보관한 회차 전용 평탄한 폴더 준비 |
| `run_ner_table.ipynb`, `entity_catalog.py` | 공통 집계는 올패스 원본에 고정. 집계 테이블에 원본별 키 없음 | 원본별 집계·재개 위치·테이블 키·조회 범위를 갖춘 뒤 리뷰 집계 |

기존 코드와 호환되는 Response 실행 이름의 예는 `run_response_2_review2_<YYYYMMDD>_<HHMMSS>_<언론사>_OPENAI_<모델>`이다. `split_part(...,7)`이 언론사가 된다. 현재 7-1번의 출력 루트에 이 이름의 폴더를 추가해 `run_response_batch`로 전달할 수 있다. **실행 이름을 맞춰도 화면·집계의 원본 범위 문제는 남는다.** 기존 실행의 DB 키를 나중에 바꾸는 방법으로 사용하지 않는다.

호환 처리를 마친 뒤 `run_ner_cleanup.ipynb`를 다음 순서로 사용한다.

1. `REVIEW_CASE='기존 검수대상'`, `REVIEW_PRESS`에 언론사를 한 곳씩 지정한다. `SOURCE_DATA_VERSION`, `SOURCE_JSON`, `REVIEW_VERSION_DIR`를 해당 회차에 맞춘다. 대상 준비 → 백업·변경안·보류 사유 확인 → 결과 저장 → 저장 결과 대조 순서로 실행한다.
2. `REVIEW_CASE='검수대상 밖'`으로 각 언론사를 처리한다. 대상 준비 → 정제 1 → 2 → 3 → 4 → 결과 저장 순서다. 원래 검수 대상으로 등록되지 않았던 문장도 이 경로에서 다룬다.
3. 검수화면에서 해당 원본·회차를 선택하고 미완료·보류·계엄기사·일괄처리를 각 기준으로 확인해 저장한다. DB `LLM검수`는 화면 `휴먼검수`, DB `휴먼검수`는 화면 `계엄기사`로 표시된다.
4. 최신 저장문을 다시 읽어 미완료·오태깅·누락을 재검증한다. 추가 수정이 끝나면 해당 원본의 최종 집계를 생성한다.

기존 대상 준비에서는 API를 새로 호출하지 않는다. LLM 결과가 없거나 원본 범위가 다른 상태에서 완료 처리를 진행하지 않는다. 기존 대상 모드는 계엄기사·일괄처리의 상태를 유지하므로 모든 대상이 자동으로 완료되지는 않는다. `INCLUDE_NEWS1=True`는 뉴스1을 처리하는 실행에만 지정한다.

`run_ner_table.ipynb` 앞부분에는 사회 분야·언론사별 10기사 추출이 남아 있다. 전체 운영에서는 앞부분을 사용하지 않고 `전체 데이터 개체명 목록 테이블 생성`의 DB 연결 설정 → 실행 순서 1 → 실행 순서 2 → 실행 순서 3을 사용한다. 전체 재생성을 명시한 경우에만 초기화 셀을 1과 2 사이에 넣는다. 중단 재개에서는 초기화하지 않는다. 현재 SQL은 올패스 전용이므로 리뷰에는 위 표의 원본 대응을 마친 뒤 적용한다.

## 7. 기록·재개와 완료 조건

| 단계 | 보관할 것 | 재개 방법 |
| --- | --- | --- |
| 원본 | 입고 JSON, 언론사별 기사·문장 수, 원본 버전 이름 | 같은 버전·입력을 명시하고 필요한 적재만 실행 |
| 룰 | 완료 manifest, 입력 SHA-256, raw/processed CSV, 사용 사전 | 검출 완료 후 같은 RUN_DIR에서 적재만 재개 |
| Decision | 고정 OUTPUT_ROOT, summary·결과·실패·로그, 정제 결과 | 같은 루트·설정, `force=False`로 미완료 대상만 처리 |
| Response | 고정 실행 루트, 실행 정보, SQLite 진행 기록, 요청·결과·실패·Parquet | 같은 모델·프롬프트·후처리·대상으로 같은 루트에서 재개 |
| DB 정제 | backup, preview, changes, pending, saved | 현재 DB와 백업의 정합성을 다시 확인하고 저장 |
| 최종 집계 | 대상 원본·회차, 진행 위치, 완료 집계 | 다른 원본과 섞이지 않는 진행 정보로 재개 |

전체 검수 완료는 Decision 통과나 Response API 성공만으로 확정하지 않는다. 원본 전체를 기존 대상과 대상 밖 두 경로로 추적하고, 보류·미완료 처리 및 최종 수정문 확인을 끝내며, 원본별 최종 집계를 대조한 상태를 완료로 본다. 추가 재검증에서도 같은 원본·회차를 명시하며 과거 완료 표시만으로 정답을 확정하지 않는다.

## 8. 노트북 폴더 정리 결과

2026-12-06 사용자 요청으로 루트의 14개 노트북을 이동했다. 운영 9개는 `execution/`, 레거시·사본·보조 도구 5개는 `temp/legacy/`에 보관했다. 삭제한 노트북은 없다.

| 위치 | 노트북 | 용도 |
| --- | --- | --- |
| execution | run_dbinsert.ipynb | 원본·Decision·Response 적재 |
| execution | run_review_rules.ipynb | 리뷰 전체 룰 검출·적재 |
| execution | run_review_decision.ipynb | 리뷰 등록·Decision·정제·적재·Response |
| execution | run_ner_cleanup.ipynb | 기존 대상·대상 밖 정제 |
| execution | run_ner_table.ipynb | 최종 개체명 집계 |
| execution | run_rule_pipeline_2.ipynb | 올패스 룰 검출 |
| execution | run_rule_pipeline_3.ipynb | 올패스 룰 후처리·등록 |
| execution | run_decision_2.ipynb | 올패스 Decision |
| execution | run_response_2.ipynb | 올패스 Response |
| temp/legacy | run_rule_pipeline.ipynb | 초기 룰·표본 분석 |
| temp/legacy | run_decision.ipynb | 과거 Decision |
| temp/legacy | run_response.ipynb | 과거 PKL 입력 Response |
| temp/legacy | run_response_2 copy.ipynb | 별도 언론사 설정이 남은 사본 |
| temp/legacy | run_tokens.ipynb | 과거 LangSmith 토큰·비용 조회 |

각 노트북의 첫 코드 셀에 경로 초기화를 추가했다. 셀을 추가하지 않아 기존 셀 번호·ID를 유지했고, 저장 출력도 유지했다. 루트·execution·temp/legacy에서 실행해도 데이터·출력의 상대경로는 프로젝트 루트 기준이 된다. 현재 장비의 고정 데이터 경로와 회차 설정은 그대로 유지한다. 첫 설정 셀을 건너뛰어 독립 구간만 실행하는 방식은 사용하지 않는다.

`src/ner_review/cleanup_validation.py`는 execution의 운영 노트북을 참조한다. 보관된 Response 사본은 운영 검증 의존성에서 제외했다. 노트북을 읽는 기존 테스트와 temp 바로 아래 실행 스크립트의 파일 참조, 운영 문서 링크도 이동 위치로 맞췄다. temp 아래의 과거 baseline·결과 스냅샷은 역사 기록이므로 수정하지 않았다.

운영 진입점은 [execution/README.md](../../execution/README.md), 보관 목록은 [temp/legacy/README.md](../../temp/legacy/README.md)를 참고한다. 이후 올패스 전용 경로를 공통 경로로 통합하면 해당 운영 노트북도 보관할 수 있다. 그때는 코드·테스트의 직접 참조를 먼저 해소하고, 고유 설정·출력·실행 이력이 남는지 확인한다. 원본 데이터와 결과 폴더는 이번 이동 대상에 포함하지 않았다.
