# Clean-room specification (frozen)

This directory is the record of the clean-room build: the functional specification as the specifying session wrote
it and the implementing session received it, state of commit `573359a`. It is **frozen and not maintained**. It
documents where the code came from ([../provenance.md](../provenance.md)); it no longer defines behaviour.

Current behaviour is defined by the tests and by these pages:

- [../configuration.md](../configuration.md) - every `DSIEM_` variable, defaults, ranges, exit codes
- [../architecture.md](../architecture.md) - processing model, state, delivery
- [../operations.md](../operations.md) - deployment, operator tools, alarms
- [../alerts.md](../alerts.md) - alert path and notifications

Where the code and this specification differ, the code and the pages above are right. Acceptance criteria keep the
numbers used here, so test names such as `test_ac07_...` still point to a criterion in [worker.md](worker.md).
