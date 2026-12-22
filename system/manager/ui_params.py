"""Settings the prebuilt params library does not know survive the manager's param clean-ups.

Params.clearAll() deletes every file in the params folder that is not a key compiled into the shipped
params_pyx.so. UI settings added later (and only to the rebuilt UI) were therefore wiped on every boot
and every ignition change, e.g. the sidebar temperature mode reverting to "Status" after a reboot.
Until params_pyx.so is rebuilt with these keys, the manager keeps them across each clear_all().
"""
import os

UI_ONLY_PARAMS = ("SidebarTemperatureMode", "LogPushMode")


def clear_all_keeping_ui_params(params, flag, keys=UI_ONLY_PARAMS) -> None:
  kept = {}
  for key in keys:
    try:
      with open(params.get_param_path(key), "rb") as f:
        kept[key] = f.read()
    except OSError:
      pass
  params.clear_all(flag)
  for key, value in kept.items():
    path = params.get_param_path(key)
    tmp = path + ".keep"
    with open(tmp, "wb") as f:
      f.write(value)
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, path)


# Requests, not settings: their compiled-in default must never be written. Download index 0 is a real
# model, so writing it replaced the chosen driving model on every start.
REQUEST_PARAMS = (b"ModelManager_DownloadIndex",)


def write_defaults(params) -> None:
  for key in params.all_keys():
    if (key if isinstance(key, bytes) else key.encode()) in REQUEST_PARAMS:
      continue
    default_value = params.get_default_value(key)
    if default_value is not None and params.get(key) is None:
      params.put(key, default_value)
