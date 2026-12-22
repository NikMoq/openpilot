# Model selector

The list of driving models comes from sunnypilot's manifest (`ModelFetcher.MODEL_URL`), the files from the links in it.

* A bundle is shown and loaded only when its `minimumSelectorVersion` equals `REQUIRED_JSON_VERSION` (`helpers.py`). sunnypilot
  raises it together with the manifest file name whenever the models are recompiled, so change both in one commit.
* The files are "plain" tinygrad artifacts (`modeld_v2/helpers.py`): GPU programs plus a reference frame, not pickled tinygrad
  objects. They do not depend on the exact tinygrad version, and the first load on a device compares the GPU output with the
  reference frame (`ArtifactMismatch` when it differs).
* `modeld_v2/warmup.py` does that first load offroad and leaves `<model>.cache` next to the file, so onroad start is quick.
* No selected bundle means the built-in model, run by `selfdrive/modeld/modeld.py`. The manager falls back to it when the
  selected file is missing, damaged or no longer in the list.
