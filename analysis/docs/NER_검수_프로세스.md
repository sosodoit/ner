##### 한국어 뉴스 NER 검수 흐름
- 검수 데이터 관리: 원문은 `ner_documents`에 보관하고, 검수결과 수정된 문장은 `ner_human_review` `ner_human_review_add` 테이블에 저장된다. 

```
전체 흐름
1. 과거 직접 검수를 통해 유형화한 반복 오류 패턴을 기반으로 사전에 정의한 룰 기반의 오류 검출을 진행.
2. 룰 기반의 오류 검출 문장 대상으로 (룰로 잡지 못하는 유형을) Decision 모델을 통해 의심되는 개체명이 있는 문장에 대한 오류 판정을 진행(문맥 판단이 필요한 태그오류여부, 태깅병합오류여부).
3. Decision 결과를 포함하여 Response 모델이 기사 전체 문맥을 읽어 NER 검수 프롬프트 기반의 정밀검수를 진행(오류의심 개체명과 판단사유를 출력).
4. 최종 오류로 판정된 문장 대상으로 휴먼검수 진행

(추가된절차)
5. (룰개선및기준변경포함) 1차 자동검수 후 review_needed = True 휴먼검수 (잔존하는 오류가 있는지)
- 대상: 전체 데이터

6. (개체명목록검증포함) 2차 자동검수 후 review_needed = True 휴먼검수 (잔존하는 오류가 있는지)
- 대상: 전체 데이터
```

1. 원문 적재
- 언론사별 태깅 JSON에서 문장 원문, 기사·문장 ID, 기사 내 순서를 저장한다.
- `ner_documents`
- [run_dbinsert](../../execution/run_dbinsert.ipynb)의 **1. ner_documents**

2. 룰 검출·전처리
- 같은 JSON에 문장·개체 규칙을 적용한다. 언론사별 후보 CSV를 만든 뒤 오탐 조건을 걸러 검수 후보를 좁힌다.
- `ner_rule_results_2`에 룰 결과, `ner_rule_results_3`에 후처리한 후보 저장
- [run_rule_pipeline_2](../../execution/run_rule_pipeline_2.ipynb) → [run_rule_pipeline_3](../../execution/run_rule_pipeline_3.ipynb)의 **후처리 대상** → [run_dbinsert](../../execution/run_dbinsert.ipynb)의 **2-1·2-2**

3. 검수대상
- 후처리한 후보를 문장 단위로 등록하고 검수 방법을 일괄처리·LLM검수·휴먼검수로 나눈다. 초기 상태는 `미완료`다.
- `ner_rule_results_3` → `ner_human_review`
- [run_rule_pipeline_3](../../execution/run_rule_pipeline_3.ipynb)의 **검수 관리 테이블 적재**

4. Decision
- LLM검수 대상의 원문과 룰 근거를 보고 태깅·병합 오류 가능성을 판정한다. `review_candidate = true`인 문장이 Response 대상이다.
- `ner_human_review` + `ner_rule_results_3` → `ner_decision_results`
- [run_decision_2](../../execution/run_decision_2.ipynb) → [run_dbinsert](../../execution/run_dbinsert.ipynb)의 **3-2**

5. Response
- 후보가 있는 기사의 전체 문장을 복원해 LLM에 전달한다. 결과에는 개체별 오류 유형, 수정 제안, 검수 필요 여부가 담긴다.
- `ner_decision_results` + `ner_documents` + 룰 근거용 `ner_rule_results` → 실행 이력 `ner_runs`, 판정 결과 `ner_reviews`
- [run_response_2](../../execution/run_response_2.ipynb) → [run_dbinsert](../../execution/run_dbinsert.ipynb)의 **4. Response 결과 적재**

6. 자동 정제·휴먼 검수
- 아래 두 경우로 나눠 정제한다. 기존 검수대상 중 남은 건은 화면에서 `미완료`로 조회해 수정하고 `완료`로 저장한다.
- `ner_human_review_add`, `ner_human_review`
- [run_ner_cleanup](../../execution/run_ner_cleanup.ipynb) → [NER 검수화면](src/ner_review_app/pages/1_ner.py) |

##### 재검증 후 자동수정

첫 설정 셀의 `REVIEW_CASE`에서 대상을 선택한다. 기존 검수대상은 `REVIEW_PRESS = ["강원일보"]`처럼 뉴스1을 제외한 한 곳씩 실행한다.

| 선택값 | 어떤 문장을 읽나 | 어디에 어떻게 저장하나 |
|---|---|---|
| `검수대상 밖` | `ner_human_review`에 없는 문장을 DB 원문부터 새로 정제한다. | 새로 수정한 문장은 `ner_human_review_add`에 추가한다. 이미 있는 행은 이번 결과로 갱신하며, 이번 결과가 원문이면 이전 수정안도 원문으로 돌아간다. |
| `기존 검수대상` | 고유 검수대상 기사 안의 기존·추가 검수문을 완료 여부와 관계없이 현재 저장문에서 대조한다. | 변경 전 행을 백업한다. 휴먼검수(DB `LLM검수`)는 최신 기준과 LLM 지적이 해소되면 완료하고 보류 사유를 기록한다. 계엄기사·일괄처리의 상태는 유지한다. 해당 언론사의 기존 수정 플래그도 대조한다. |

**현재 t8 회차**에서 남은 언론사는 뉴스1·뉴시스·이데일리다. 5단계에서 `CURRENT_PRESS`를 한 곳씩 지정한다. 각 실행이 끝나면 적재 노트북의 `run_dir`에 해당 t8 결과 폴더의 실제 경로를 넣는다.

검수가 끝난 뒤에는 [run_ner_table](../../execution/run_ner_table.ipynb)에서 최종 문장 기준 개체명별 출현 빈도(`ner_entity_frequency`)와 기사·문장별 위치(`ner_entity_location`)를 집계한다.