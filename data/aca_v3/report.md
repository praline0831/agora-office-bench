# ACA V3 hardening report

- claims: 195 (families ≈ 65)
- by template: {'X1': 21, 'X2': 42, 'X3': 18, 'X4': 21, 'X5': 51, 'X7': 42}
- oracle strict+binding pass: 195 / 195
- program replay / twin / binding / scope errors: 0
- structural errors: 0
- oracle failures: 0
- bare-number evidence: {'rejected_by_binding': 195} (base strict passes but binding rejects)
- evidence quotes limited to ≤ 700 chars; binding requires value+row label in one quote,
  plus column header (period) and table unit quotes.
