#!/usr/bin/env bash
# Our "comma Connect": the UI asks the local connectd for drive stats and the device state
# (sunnypilot/diag/connectd.py); comma/Mr.One servers are not used (athenad, uploader, statsd are off).
export API_HOST='http://127.0.0.1:8781'

exec ./launch_chffrplus.sh
