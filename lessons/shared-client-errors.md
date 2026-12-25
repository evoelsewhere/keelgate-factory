---
for: builder, build-verifier, risk-reviewer
paths: backend/internal/platform/clients/
from: https://github.com/evoelsewhere/keelgate/pull/9#issuecomment-7981816568 https://github.com/evoelsewhere/keelgate/pull/9#issuecomment-7982126313
added: 2026-12-25
until: 2027-06-23
---
Before a shared client returns another error for a case, find every caller that tests for that error with `errors.Is`. In pull request 9 a refused token became `ErrNotFound`, and a caller far away then told people that their file does not exist. A new case gets an error value of its own, and a test at the caller.
