#!/bin/sh
set -eu
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH=".:qualification${PYTHONPATH:+:$PYTHONPATH}"
ECHO_DATA_DIR=$(mktemp -d)
export ECHO_DATA_DIR
trap 'rm -rf -- "$ECHO_DATA_DIR"' EXIT
unset ECHO_SOPHROMETIS_LIGHT
python -m unittest discover -s qualification/tests -q
python qualification/guard_api_smoke.py -q
python qualification/echo_memory_smoke.py -q
python sl08_checks.py -q
ECHO_SOPHROMETIS_LIGHT=1 python - <<'PY'
from echo_app.routes import app
from echo_app.config import SL08
assert SL08
r=app.test_client().post('/chat',json=dict(session_id='x',message='/remember city = Berlin'))
assert r.json['local'] and 'Berlin' in r.json['reply']
PY
python - <<'PY'
import sys
from echo_app.routes import app
from echo_app.config import SL08
assert not SL08 and 'sophrometis_light' not in sys.modules
r=app.test_client().post('/chat',json=dict(session_id='x',message='/recall city'))
assert r.json['local'] and 'Berlin' in r.json['reply']
print('Restart rollback with same test database passed')
PY
python -m unittest discover -q
