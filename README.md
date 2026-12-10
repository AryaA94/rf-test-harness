# rf-test-harness

A Python test automation harness for RF amplifier testing. **All instruments and
all devices under test (DUTs) are simulated in software:** the signal generator
and spectrum analyzer are mock SCPI servers on local TCP sockets, and the
amplifier is a numerical model. No real hardware was used. The point of the
project is the test software: instrument drivers, measurement routines, limit
checking, data logging, statistics and reporting.

> Work in progress. Sections below are filled in as each milestone lands.

## Quickstart

```bash
git clone https://github.com/AryaA94/rf-test-harness.git
cd rf-test-harness
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt -e .
pytest
```

## License

MIT, see [LICENSE](LICENSE).
