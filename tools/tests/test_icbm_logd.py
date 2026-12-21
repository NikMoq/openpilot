import test_remote_diag  # noqa: F401 -- installs the openpilot.sunnypilot module stubs
from types import SimpleNamespace

from openpilot.sunnypilot.diag import icbm_logd


def _status(**kw):
  base = dict(signatureMatched=True, protocolValid=True, pandaCount=1, state=3, button=2, reason=0,
              requestId=7, txCounter=12, statusMonoTimeNs=99)
  base.update(kw)
  return SimpleNamespace(**base)


def test_rows_match_header_columns():
  n = icbm_logd.HEADER.count(",")
  s = icbm_logd.status_row(1797501704.25, 5, _status(), True)
  c = icbm_logd.command_row(1797501704.25, 6, SimpleNamespace(requestId=7, button=2, valid=True), True)
  assert s.count(",") == n and c.count(",") == n
  assert s.startswith("2026-") and ",status,1,1,1,3,2,0,7,12,99," in s
  assert ",command," in c and c.rstrip().endswith(",7,2,1,1,0")


def test_status_key_changes_on_state_and_reason():
  a = icbm_logd.status_key(_status(), True)
  assert a == icbm_logd.status_key(_status(), True)
  assert a != icbm_logd.status_key(_status(state=4), True)
  assert a != icbm_logd.status_key(_status(reason=5), True)
  assert a != icbm_logd.status_key(_status(), False)


def test_writer_rotates_hourly_and_trims(tmp_path):
  w = icbm_logd.Writer(tmp_path)
  w.write(0.0, "a\n")
  w.write(3600.0, "b\n")
  files = sorted(p.name for p in tmp_path.glob("icbm_*.csv"))
  assert files == ["icbm_19700101_00.csv", "icbm_19700101_01.csv"]
  assert (tmp_path / files[0]).read_text() == icbm_logd.HEADER + "a\n"
  w.f.close()
  icbm_logd.trim_dir(tmp_path, max_bytes=len(icbm_logd.HEADER) + 3)
  assert [p.name for p in tmp_path.glob("icbm_*.csv")] == ["icbm_19700101_01.csv"]
