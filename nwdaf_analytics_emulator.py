"""
nwdaf_analytics_emulator.py -- stands in for an NWDAF producing the
QOS_SUSTAINABILITY analytics ID (TS 23.288) per shuttle.

This is the predictive half of the D2 condition: instead of waiting for a
confirmed GPS-loss event, it scores incoming telemetry continuously with an
LSTM autoencoder and reports a threshold-crossing BEFORE the hard-loss event
would fire. NEF relays its output to whichever AF subscribed via
Nnef_AnalyticsExposure -- this emulator never talks to an AF directly.

  POST /register  {"gpsi": str, "analyticsId": str}   -- called by NEF on subscribe
  POST /ingest     {"gpsi": str, "precisionGpsProxy": float, "lidarMbps": float}
                                                        -- called by shuttle_app.py

Lifecycle per shuttle: collect WARMUP_SAMPLES of nominal telemetry, fit a
small autoencoder on it (self-calibration, no pre-existing dataset needed),
derive an error threshold from the training residuals, then score every new
sliding window and notify NEF on a NORMAL<->ANOMALOUS state transition
(debounced by CONSECUTIVE_TO_TRIGGER to avoid flapping on single-sample
noise).
"""
import csv
import os
import threading
import time
import urllib.request
import json as json_lib

import torch
torch.set_num_threads(1)
import torch.nn as nn

from common import JsonHandler, serve, CP_NS_IP, NWDAF_PORT, NEF_BASE, now_str

TELEMETRY_CSV = "telemetry_log.csv"
TRAINING_CSV = "training_log.csv"
_csv_lock = threading.Lock()


def _log_telemetry(gpsi, precision_gps_proxy, lidar_mbps, reconstruction_error, threshold, state):
    is_new = not os.path.exists(TELEMETRY_CSV)
    with _csv_lock, open(TELEMETRY_CSV, "a", newline="") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["timestamp", "gpsi", "precision_gps_proxy", "lidar_mbps",
                        "reconstruction_error", "threshold", "state"])
        w.writerow([time.time(), gpsi, precision_gps_proxy, lidar_mbps,
                    reconstruction_error, threshold, state])


def _log_training(gpsi, run_id, epoch_losses):
    """One row per epoch. run_id (the training call's start time) lets the
    plot pick out just the latest calibration if _train() ran more than
    once for this gpsi (see the WARMUP_SAMPLES race noted in ingest())."""
    is_new = not os.path.exists(TRAINING_CSV)
    with _csv_lock, open(TRAINING_CSV, "a", newline="") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["run_id", "gpsi", "epoch", "loss"])
        for epoch, loss in enumerate(epoch_losses):
            w.writerow([run_id, gpsi, epoch, loss])

SEQ_LEN = 10
FEATURES = 2  # [precision_gps_proxy, lidar_mbps]
HIDDEN = 8
WARMUP_SAMPLES = 30
CONSECUTIVE_TO_TRIGGER = 3


class LSTMAutoencoder(nn.Module):
    def __init__(self, features=FEATURES, hidden=HIDDEN):
        super().__init__()
        self.encoder = nn.LSTM(features, hidden, batch_first=True)
        self.decoder = nn.LSTM(hidden, features, batch_first=True)

    def forward(self, x):  # x: (batch, seq, features)
        _, (h, _) = self.encoder(x)
        h_seq = h[-1].unsqueeze(1).repeat(1, x.size(1), 1)
        out, _ = self.decoder(h_seq)
        return out


class ShuttleState:
    def __init__(self, gpsi):
        self.gpsi = gpsi
        self.buffer = []
        self.calibration = []
        self.model = None
        self.mean = None
        self.std = None
        self.threshold = None
        self.trained = False
        self.consecutive_high = 0
        self.consecutive_low = 0
        self.state = "NORMAL"
        self.lock = threading.Lock()


STATES = {}
PRETRAINED_MODEL_DIR = os.environ.get("PRETRAINED_MODEL_DIR")  # e.g. "models" -- set to skip live calibration


def _try_load_pretrained(gpsi):
    if not PRETRAINED_MODEL_DIR:
        return False
    path = f"{PRETRAINED_MODEL_DIR}/{gpsi}.pt"
    if not os.path.exists(path):
        return False
    ckpt = torch.load(path, weights_only=False)
    model = LSTMAutoencoder()
    model.load_state_dict(ckpt["state_dict"])
    model.eval()
    state = STATES.setdefault(gpsi, ShuttleState(gpsi))
    with state.lock:
        state.model, state.mean, state.std = model, ckpt["mean"], ckpt["std"]
        state.threshold = ckpt["threshold"]
        state.trained = True
    print(f"[nwdaf] {gpsi}: loaded PRE-TRAINED model from {path}, threshold={ckpt['threshold']:.5f} "
          f"-- live calibration skipped, ready from t=0")
    return True


def _post(url, payload):
    data = json_lib.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                  headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=2)


def _windows(samples, seq_len):
    return [samples[i:i + seq_len] for i in range(len(samples) - seq_len + 1)]


def _train(state):
    windows = _windows(state.calibration, SEQ_LEN)
    if len(windows) < 5:
        return
    x = torch.tensor(windows, dtype=torch.float32)
    mean = x.mean(dim=(0, 1))
    std = x.std(dim=(0, 1)).clamp_min(1e-3)
    x_norm = (x - mean) / std

    model = LSTMAutoencoder()
    opt = torch.optim.Adam(model.parameters(), lr=0.01)
    loss_fn = nn.MSELoss(reduction="none")
    run_id = time.time()
    epoch_losses = []
    for epoch in range(60):
        opt.zero_grad()
        out = model(x_norm)
        loss = loss_fn(out, x_norm).mean()
        loss.backward()
        opt.step()
        epoch_losses.append(float(loss.item()))
    _log_training(state.gpsi, run_id, epoch_losses)

    with torch.no_grad():
        out = model(x_norm)
        per_window_err = loss_fn(out, x_norm).mean(dim=(1, 2))
    threshold = float(per_window_err.mean() + 3 * per_window_err.std())

    with state.lock:
        state.model, state.mean, state.std = model, mean, std
        state.threshold = threshold
        state.trained = True
    print(f"[nwdaf] {state.gpsi}: calibrated on {len(windows)} nominal windows, threshold={threshold:.5f}")


def _score(state):
    if not state.trained or len(state.buffer) < SEQ_LEN:
        return None
    window = state.buffer[-SEQ_LEN:]
    x = torch.tensor([window], dtype=torch.float32)
    x_norm = (x - state.mean) / state.std
    with torch.no_grad():
        out = state.model(x_norm)
        err = float(((out - x_norm) ** 2).mean())
    return err


def ingest(gpsi, precision_gps_proxy, lidar_mbps):
    state = STATES.setdefault(gpsi, ShuttleState(gpsi))
    sample = [precision_gps_proxy, lidar_mbps]

    with state.lock:
        state.buffer.append(sample)
        state.buffer = state.buffer[-200:]
        if not state.trained:
            state.calibration.append(sample)
            ready_to_train = (len(state.calibration) >= WARMUP_SAMPLES
                               and len(state.calibration) % 10 == 0)
        else:
            ready_to_train = False

    if ready_to_train:
        threading.Thread(target=_train, args=(state,), daemon=True).start()

    if not state.trained:
        _log_telemetry(gpsi, precision_gps_proxy, lidar_mbps, None, None, "CALIBRATING")
        return

    err = _score(state)
    if err is None:
        _log_telemetry(gpsi, precision_gps_proxy, lidar_mbps, None, state.threshold, state.state)
        return

    with state.lock:
        if err > state.threshold:
            state.consecutive_high += 1
            state.consecutive_low = 0
        else:
            state.consecutive_low += 1
            state.consecutive_high = 0

        transition = None
        if state.consecutive_high >= CONSECUTIVE_TO_TRIGGER and state.state == "NORMAL":
            state.state = "ANOMALOUS"
            transition = True
        elif state.consecutive_low >= CONSECUTIVE_TO_TRIGGER and state.state == "ANOMALOUS":
            state.state = "NORMAL"
            transition = False

    if transition is not None:
        _notify(gpsi, err, transition)

    _log_telemetry(gpsi, precision_gps_proxy, lidar_mbps, err, state.threshold, state.state)


def _notify(gpsi, score, threshold_crossed):
    try:
        _post(f"{NEF_BASE}/internal/nwdaf-callback", {
            "gpsi": gpsi, "analyticsId": "QOS_SUSTAINABILITY",
            "score": score, "thresholdCrossed": threshold_crossed,
            "ts": time.time(),
        })
        print(f"[{now_str()}] [nwdaf] {gpsi}: {'ANOMALY' if threshold_crossed else 'RECOVERED'} score={score:.5f}")
    except Exception as exc:
        print(f"[nwdaf] warning: notify failed for {gpsi}: {exc}")


class NwdafHandler(JsonHandler):
    def do_POST(self):
        if self.path == "/register":
            body = self._read_json()
            STATES.setdefault(body["gpsi"], ShuttleState(body["gpsi"]))
            _try_load_pretrained(body["gpsi"])
            self._send_json(200, {"registered": body["gpsi"]})
        elif self.path == "/ingest":
            body = self._read_json()
            ingest(body["gpsi"], body["precisionGpsProxy"], body["lidarMbps"])
            self._send_json(200, {})
        else:
            self._send_json(404, {"error": "no such resource"})


if __name__ == "__main__":
    serve(NwdafHandler, CP_NS_IP, NWDAF_PORT, "NWDAF-emulator")
    while True:
        time.sleep(3600)
