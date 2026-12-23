# ACA V3.2 hard-65 自检报告

- 题目数：65（跨档案 47 + 缺证 18）
- verdict 分布：{'INSUFFICIENT': 18, 'REFUTED': 25, 'SUPPORTED': 22}
- 模板分布：{'U': 18, 'X7': 5, 'X8': 5, 'X3': 2, 'X10': 5, 'X9': 5, 'X5': 7, 'X11': 4, 'X2': 5, 'X4': 3, 'X6': 3, 'X1': 3}
- 领域分布：{'Finance & Economics': 49, 'Healthcare & Medicine': 5, 'Agriculture, Resources & Energy': 3, 'Architecture, Construction, Real Estate & Facilities': 4, 'Technology, Software & Manufacturing': 2, 'Business, Management, Marketing & Sales': 2}
- 语言分布：{'zh': 63, 'en': 2}
- 原始表白名单审计：47/47 通过
- 近重复措辞组：0；scope 复用上限 4（实际最大 4，26 组不同 scope）
- U 缺证复证错误：0
- 变异测试：{'u_oracle_ok': 18, 'u_false_support_rejected': 18, 'u_nonnull_rejected': 18, 'u_evidence_rejected': 18, 'oracle_ok': 47, 'bare_base_pass': 47, 'bare_binding_reject': 47, 'wrong_value_reject': 47, 'missing_evidence_reject': 47, 'wrong_verdict_reject': 47}
- 度量自测：oracle strict=1.000, F1=1.000；naive false_support=1.000
- 确定性重建：{'checked': True, 'ok': True, 'files': {'claims.jsonl': True, 'gold.jsonl': True, 'questions.jsonl': True}}
- 错误数：0
