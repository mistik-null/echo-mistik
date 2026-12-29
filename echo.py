#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Anonimos Web
"""
Echo v0.4.0 — local companion with Mnema Light
"""

from echo_app.config import PORT
from echo_app.routes import app

if __name__ == "__main__":
    print("ECHO running at http://localhost:5000")
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
