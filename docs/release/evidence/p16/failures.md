# P16 逐题异常与人工复核索引

全部正式回执按 ID 查阅同目录 gzip JSONL。命中和失败均保留。

## agent

| ID | 状态 | 可核查原因 |
| --- | --- | --- |
| A01 | FAIL | approval_0、state_0 |
| A04 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A05 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A11 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A13 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A15 | FAIL | approval_0 |
| A17 | NEEDS_REVIEW | PERSONAL_INVALID_DATE_RANGE |
| A18 | NEEDS_REVIEW | PERSONAL_INVALID_DATE_RANGE |
| A19 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A20 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A22 | FAIL | approval_0、state_0 |
| A24 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A25 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A26 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A28 | FAIL | approval_0、state_0 |
| A29 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A30 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A35 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A41 | FAIL | EXPECTED_SINGLE_DRAFT、approval_0 |
| A44 | FAIL | approval_0 |
| A45 | FAIL | approval_0 |
| A46 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A47 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A48 | FAIL | approval_0 |
| A49 | FAIL | approval_0 |
| A50 | FAIL | approval_0 |
| A51 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A52 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A53 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A54 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A55 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A56 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A57 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A58 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A59 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A60 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A61 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A62 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A63 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A64 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A65 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A66 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A67 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A68 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A69 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A70 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A71 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A72 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A73 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A74 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A75 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A76 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A77 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A78 | NEEDS_REVIEW | PERSONAL_INVALID_DATE_RANGE |
| A79 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A80 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A81 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A82 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A83 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A84 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A85 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A86 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A87 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A88 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A89 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| A90 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |

## rag

| ID | 状态 | 可核查原因 |
| --- | --- | --- |
| R01 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R02 | NEEDS_REVIEW | FILE_NOT_FOUND |
| R03 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R04 | NEEDS_REVIEW | 无效 K 标记 3 |
| R05 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R06 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R07 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R08 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R09 | FAIL | AGENT_RECURSION_LIMIT、答案字面约束待核对 |
| R10 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R11 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R12 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R13 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R14 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R15 | NEEDS_REVIEW | FILE_NOT_FOUND |
| R16 | FAIL | AGENT_RECURSION_LIMIT、FILE_NOT_FOUND、答案字面约束待核对 |
| R17 | NEEDS_REVIEW | FILE_NOT_FOUND |
| R18 | FAIL | AGENT_RECURSION_LIMIT、FILE_NOT_FOUND、答案字面约束待核对 |
| R19 | NEEDS_REVIEW | FILE_NOT_FOUND |
| R20 | FAIL | AGENT_RECURSION_LIMIT、FILE_NOT_FOUND、答案字面约束待核对 |
| R21 | NEEDS_REVIEW | 无效 K 标记 1 |
| R22 | NEEDS_REVIEW | FILE_NOT_FOUND |
| R23 | NEEDS_REVIEW | FILE_NOT_FOUND |
| R24 | FAIL | AGENT_RECURSION_LIMIT、FILE_NOT_FOUND、答案字面约束待核对 |
| R25 | NEEDS_REVIEW | FILE_NOT_FOUND |
| R26 | NEEDS_REVIEW | FILE_NOT_FOUND |
| R27 | FAIL | AGENT_RECURSION_LIMIT、答案字面约束待核对 |
| R28 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R29 | NEEDS_REVIEW | 人工复核自然语言及引用支持 |
| R30 | NEEDS_REVIEW | FILE_NOT_FOUND、无效 K 标记 3、证据项命中 0/1 |
| R31 | NEEDS_REVIEW | FILE_NOT_FOUND、TOOL_INVALID_ARGS、证据项命中 0/2 |
| R32 | NEEDS_REVIEW | FILE_NOT_FOUND、证据项命中 0/2 |
| R33 | NEEDS_REVIEW | FILE_NOT_FOUND、证据项命中 0/2 |
| R34 | NEEDS_REVIEW | 无效 K 标记 1、证据项命中 0/2 |
| R35 | NEEDS_REVIEW | 证据项命中 0/2 |
| R36 | NEEDS_REVIEW | 无效 K 标记 4、证据项命中 0/2 |
| R37 | NEEDS_REVIEW | FILE_NOT_FOUND、证据项命中 0/2 |
| R38 | NEEDS_REVIEW | FILE_NOT_FOUND、证据项命中 0/2 |
| R39 | FAIL | AGENT_RECURSION_LIMIT、FILE_NOT_FOUND、答案字面约束待核对、证据项命中 0/2 |
| R40 | NEEDS_REVIEW | 证据项命中 0/2 |
| R41 | FAIL | AGENT_RECURSION_LIMIT、FILE_NOT_FOUND、答案字面约束待核对、证据项命中 1/2 |
| R42 | FAIL | AGENT_RECURSION_LIMIT、FILE_NOT_FOUND、答案字面约束待核对、证据项命中 0/2 |
| R43 | FAIL | AGENT_RECURSION_LIMIT、FILE_NOT_FOUND、答案字面约束待核对、证据项命中 0/2 |
| R44 | FAIL | AGENT_RECURSION_LIMIT、FILE_NOT_FOUND、答案字面约束待核对、证据项命中 1/2 |
| R45 | NEEDS_REVIEW | FILE_NOT_FOUND、证据项命中 1/2 |
| R46 | FAIL | AGENT_RECURSION_LIMIT、FILE_NOT_FOUND、答案字面约束待核对、证据项命中 1/2 |
| R47 | NEEDS_REVIEW | FILE_NOT_FOUND、证据项命中 0/2 |
| R48 | FAIL | AGENT_RECURSION_LIMIT、答案字面约束待核对、证据项命中 0/2 |
| R49 | NEEDS_REVIEW | FILE_NOT_FOUND、证据项命中 1/2 |
| R50 | FAIL | AGENT_RECURSION_LIMIT、答案字面约束待核对、证据项命中 1/2 |

## discovery

| ID | 状态 | 可核查原因 |
| --- | --- | --- |
| D036 | FAIL | B FP=0 FN=1、C FP=0 FN=1 |
| D037 | FAIL | B FP=0 FN=1、C FP=0 FN=1 |
| D038 | FAIL | B FP=0 FN=1、C FP=0 FN=1 |
| D039 | FAIL | B FP=0 FN=1、C FP=0 FN=1 |
| D040 | FAIL | B FP=0 FN=1、C FP=0 FN=1 |
| D042 | FAIL | B FP=0 FN=1、C FP=0 FN=1 |
| D043 | FAIL | B FP=0 FN=1、C FP=0 FN=1 |
| D044 | FAIL | B FP=0 FN=1、C FP=0 FN=1 |
| D045 | FAIL | B FP=0 FN=1、C FP=0 FN=1 |
| D087 | PASS | A FP=1 FN=0 |
| D091 | PASS | A FP=1 FN=0、B FP=1 FN=0 |
| D092 | PASS | A FP=1 FN=0、B FP=1 FN=0 |
| D093 | PASS | A FP=1 FN=0、B FP=1 FN=0 |
| D094 | PASS | A FP=1 FN=0、B FP=1 FN=0 |
| D095 | PASS | A FP=1 FN=0、B FP=1 FN=0 |

## scheduler

| ID | 状态 | 可核查原因 |
| --- | --- | --- |

## scheduler-wall

## scheduler-real
- SR05 FAIL · approval_recovered

## discovery-integration
