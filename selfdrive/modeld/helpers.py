import sys
from pathlib import Path

from openpilot.system.hardware import TICI

MODELS_DIR = Path(__file__).resolve().parent / 'models'


def load_oob(path):
  # pickles are compiled on the device with tinygrad's out-of-band protocol-5 buffers
  from tinygrad import Context
  device = 'QCOM' if TICI else 'METAL' if sys.platform == 'darwin' else 'CPU'
  with Context(DEV=device):
    from tinygrad_repo.examples.openpilot.helpers import load_pickle
    return load_pickle(path, out_of_band=True)
