# SDRCC 0.80.81 – Receiver Configuration

- Hardware serial changes synchronize bound, selected decoders even if another decoder has no binding. Unbound/omitted decoder must be stopped; helper never writes an empty serial.
- Explicit manual re-apply retries decoder synchronization; background unchanged scans remain non-mutating.
- AIS installer, helper and observer agree on disabled inputs and reject ambiguous active inputs.
- Final active decoder runtime verification failure rolls back the privileged transaction.
- Assignment feedback distinguishes configuration, active verification and unverified runtime; shows expected/configured serials. Hardware binding UI explains physical identity vs reception role.
- Extend receiver regression tests for partial binding, failed sync recovery, explicit retry and AIS active inputs.
- Keep existing receiver authorities, role assignment endpoint, config files and recovery protections. No data migration. UI locations retained to avoid introducing another editing surface.
