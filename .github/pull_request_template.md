## Summary

Describe the user-visible problem and the resulting behaviour.

## Type of change

- [ ] Bug fix
- [ ] New or changed entity behaviour
- [ ] Configuration or reauthentication change
- [ ] Documentation or translation change
- [ ] Internal refactor

## Verification

- [ ] `python scripts/verify.py`
- [ ] `python -m unittest discover -s tests -v`
- [ ] `ruff check .`
- [ ] `ruff format --check .`
- [ ] Relevant tests were added or updated
- [ ] Tested with a real device, or clearly marked why that was not applicable

## Customer isolation, privacy, and safety

- [ ] Customer access uses only the documented customer-scoped Medusa API
- [ ] Missing or ambiguous values remain unknown rather than becoming a healthy state
- [ ] Provider connectivity is not inferred only from data age
- [ ] No password, token, customer identifier, device identifier, location, or usage data is logged or exposed in diagnostics, fixtures, or screenshots
- [ ] Valve commands are never retried automatically
- [ ] Separate close/open permissions, session scopes, current-state checks and the shared command journal cannot be bypassed
- [ ] No setup, recovery, restart or repeated close action automatically opens the valve
- [ ] The requested valve state is not applied optimistically; the Medusa-confirmed state remains authoritative
- [ ] Not applicable items are explained below

## Documentation and translations

- [ ] `README.md` and `README.de.md` are aligned where user-visible behaviour changed
- [ ] English and German translations are aligned where UI text changed
- [ ] Cloud dependency, update timing, and known limitations remain accurate
- [ ] Screenshots and examples contain no customer or device-identifying data

## Additional notes or screenshots

Add sanitized evidence, limitations, rollout notes, and linked issues here.
