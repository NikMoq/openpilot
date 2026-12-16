/**
 * Relay setup by QR code (sunnypilot/diag/qrscan.py) and the device key as a QR code.
 *
 * Header-only on purpose (the shipped UI compile list comes from compile_commands.json) and
 * without Q_OBJECT (no moc step): lambdas only, strings in the "DiagQr" translation context.
 *
 * Protocol with the scanner (files under the diag root, see qrgate.py):
 *   qr/request.json  written while this screen is open, refreshed every 15 s (scanner + camera run)
 *   qr/state.json    scanner progress; "found" carries a summary and a token, "applied" the add-device line
 *   qr/confirm.json  {"token": ...} when the owner presses Apply; nothing is applied without it
 *   qr/preview.pgm   camera snapshot from the scanner (shown instead of a live GL view)
 */
#pragma once

#include <algorithm>

#include <QrCode.hpp>

#include <QCoreApplication>
#include <QDateTime>
#include <QElapsedTimer>
#include <QFileInfo>
#include <QHBoxLayout>
#include <QImage>
#include <QJsonArray>
#include <QLabel>
#include <QPixmap>
#include <QPushButton>
#include <QSaveFile>
#include <QTimer>
#include <QVBoxLayout>

#include "selfdrive/ui/qt/widgets/input.h"
#ifdef SUNNYPILOT
#include "selfdrive/ui/sunnypilot/ui.h"  // device() is DeviceSP there
#else
#include "selfdrive/ui/ui.h"
#endif
#include "selfdrive/ui/sunnypilot/qt/diag_channel.h"

namespace diag_qr {

// Not "tr": inside DialogBase subclasses that name would resolve to DialogBase::tr (wrong context).
inline QString qrTr(const char *text) { return QCoreApplication::translate("DiagQr", text); }

inline QPixmap qrPixmap(const QString &text, int side) {
  const qrcodegen::QrCode qr = qrcodegen::QrCode::encodeText(text.toUtf8().constData(), qrcodegen::QrCode::Ecc::MEDIUM);
  const int size = qr.getSize(), border = 3, total = size + 2 * border;
  QImage image(total, total, QImage::Format_RGB32);
  image.fill(qRgb(255, 255, 255));
  for (int y = 0; y < size; y++) {
    for (int x = 0; x < size; x++) {
      if (qr.getModule(x, y)) image.setPixel(x + border, y + border, qRgb(0, 0, 0));
    }
  }
  const int scale = std::max(1, side / total);  // integer scale: crisp modules
  return QPixmap::fromImage(image.scaled(total * scale, total * scale, Qt::KeepAspectRatio, Qt::FastTransformation));
}

inline bool writeJson(const QString &name, const QJsonObject &object) {
  if (!QDir().mkpath(diag_channel::root() + "/qr")) return false;
  QFile::setPermissions(diag_channel::root() + "/qr", QFileDevice::ReadOwner | QFileDevice::WriteOwner | QFileDevice::ExeOwner);
  QSaveFile file(diag_channel::root() + "/qr/" + name);
  if (!file.open(QIODevice::WriteOnly)) return false;
  file.write(QJsonDocument(object).toJson(QJsonDocument::Compact));
  file.setPermissions(QFileDevice::ReadOwner | QFileDevice::WriteOwner);
  return file.commit();
}

inline void touchRequest() { writeJson("request.json", {{"t", QDateTime::currentMSecsSinceEpoch() / 1000.0}, {"source", "ui"}}); }

inline void openRequest() {
  QFile::remove(diag_channel::root() + "/qr/state.json");  // never show a previous run's result
  QFile::remove(diag_channel::root() + "/qr/confirm.json");
  touchRequest();
  diag_channel::audit("qr_screen_open");
}

inline void closeRequest() {
  QFile::remove(diag_channel::root() + "/qr/request.json");
  QFile::remove(diag_channel::root() + "/qr/confirm.json");
}

inline QJsonObject state() { return diag_channel::readJson("qr/state.json", 16 * 1024); }

// `setup_relay.sh add-device` line for the current device key (empty when there is no key yet).
inline QString addDeviceLine() {
  QFile file(diag_channel::root() + "/private/id_ed25519.pub");
  if (file.size() > 4096 || !file.open(QIODevice::ReadOnly)) return {};
  const QString key = QString::fromUtf8(file.readLine()).trimmed();
  if (!key.startsWith("ssh-")) return {};
  int port = 22001;
  const QJsonArray servers = diag_channel::readJson("config.json").value("servers").toArray();
  if (!servers.isEmpty()) port = servers.first().toObject().value("remote_port").toInt(22001);
  return QString("sudo bash setup_relay.sh add-device \"%1\" %2").arg(key).arg(port);
}

// Camera snapshot written by the scanner (qr/preview.pgm, mirrored, ~2 per second). A plain image on purpose:
// a live QOpenGLWidget in this top-level dialog crashed the UI on Wayland some seconds after the dialog closed.
class PreviewView : public QLabel {
public:
  explicit PreviewView(QWidget *parent) : QLabel(parent) {
    setAlignment(Qt::AlignCenter);
    setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Ignored);  // a new picture never re-lays out the dialog
    setStyleSheet("background-color: #111111; border-radius: 10px;");
  }
  void refresh() {
    const QFileInfo info(diag_channel::root() + "/qr/preview.pgm");
    const QDateTime stamp = info.exists() ? info.lastModified() : QDateTime();
    if (stamp == shown) return;
    shown = stamp;
    QImage image;
    if (stamp.isValid() && info.size() < 2 * 1024 * 1024) image.load(info.filePath(), "PGM");
    if (image.isNull()) { clear(); return; }
    setPixmap(QPixmap::fromImage(image.scaled(size(), Qt::KeepAspectRatio, Qt::SmoothTransformation)));
  }

private:
  QDateTime shown;
};

inline QLabel *label(const QString &style, QWidget *parent) {
  QLabel *l = new QLabel(parent);
  l->setWordWrap(true);
  l->setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Preferred);  // wrap within the given width
  l->setStyleSheet(style);
  return l;
}

class ScanDialog : public DialogBase {
public:
  explicit ScanDialog(QWidget *parent, bool vpn) : DialogBase(parent), vpn(vpn) {
    QHBoxLayout *layout = new QHBoxLayout(this);
    layout->setContentsMargins(40, 40, 40, 40);
    layout->setSpacing(40);

    camera = new PreviewView(this);
    layout->addWidget(camera, 1);

    // Fixed-width panel: long unbreakable text (the device key) must wrap, not squeeze the camera view.
    QWidget *side = new QWidget(this);
    side->setFixedWidth(1000);
    QVBoxLayout *panel = new QVBoxLayout(side);
    panel->setContentsMargins(0, 0, 0, 0);
    panel->setSpacing(24);
    QLabel *title = label("font-size: 64px; font-weight: bold;", this);
    title->setText(vpn ? qrTr("VPN QR code") : qrTr("Server QR code"));
    panel->addWidget(title);
    status = label("font-size: 46px;", this);
    panel->addWidget(status);
    details = label("font-size: 38px; color: #BDBDBD;", this);
    panel->addWidget(details);
    code = new QLabel(this);
    code->setAlignment(Qt::AlignCenter);
    code->setVisible(false);
    panel->addWidget(code, 0, Qt::AlignHCenter);
    panel->addStretch(1);

    QHBoxLayout *buttons = new QHBoxLayout();
    buttons->setSpacing(30);
    closeBtn = new QPushButton(qrTr("Cancel"), this);
    applyBtn = new QPushButton(qrTr("Apply"), this);
    applyBtn->setStyleSheet("QPushButton { background-color: #465BEA; } QPushButton:pressed { background-color: #3049F4; }");
    applyBtn->setVisible(false);
    buttons->addWidget(closeBtn);
    buttons->addWidget(applyBtn);
    panel->addLayout(buttons);
    layout->addWidget(side);

    QObject::connect(closeBtn, &QPushButton::clicked, this, [this]() { reject(); });
    QObject::connect(applyBtn, &QPushButton::clicked, this, [this]() {
      if (!token.isEmpty() && writeJson("confirm.json", {{"token", token}})) {
        diag_channel::audit("qr_confirm");
        applyBtn->setEnabled(false);
        status->setText(qrTr("Applying…"));
      }
    });
    QObject::connect(this, &QDialog::finished, this, [this]() {
      timer->stop();
      closeRequest();
    });

    openRequest();
    heartbeat.start();
    timer = new QTimer(this);
    QObject::connect(timer, &QTimer::timeout, this, [this]() { refresh(); });
    timer->start(500);
    refresh();
  }

  static void run(QWidget *parent, bool vpn) {
    ScanDialog dialog(parent, vpn);
    dialog.exec();
  }

private:
  void refresh() {
    // Offroad the UI closes Settings (and this dialog with it) after 30 s without a touch;
    // aiming a phone at the camera is not a touch.
    device()->resetInteractiveTimeout();
    camera->refresh();
    if (heartbeat.elapsed() > 15000) {
      touchRequest();
      heartbeat.restart();
    }
    const QJsonObject st = state();
    const double age = QDateTime::currentMSecsSinceEpoch() / 1000.0 - st.value("updated_at").toDouble();
    const QString s = (st.isEmpty() || age > 30) ? QString() : st.value("state").toString();
    applyBtn->setVisible(s == "found");
    if (s == "found") {
      const QJsonObject summary = st.value("summary").toObject();
      if (token != st.value("token").toString()) {
        token = st.value("token").toString();
        applyBtn->setEnabled(true);
      }
      QStringList transports;
      for (const auto &t : summary.value("transports").toArray()) transports << t.toString();
      if (transports.contains("vpn-subscription")) {
        status->setText(qrTr("VPN subscription found (%1)").arg(summary.value("address").toString()));
        details->setText(qrTr("The device will pick the fastest working VPN server by itself. Apply?"));
      } else {
        status->setText(qrTr("Server found: %1 (%2)").arg(summary.value("name").toString(), summary.value("address").toString()));
        details->setText(qrTr("Routes: %1 — %2.").arg(summary.value("routes").toInt()).arg(transports.join(", ")) + "\n\n" +
                         qrTr("The remote access channel will stay on while the device runs. Apply these settings?"));
      }
    } else if (s == "applied") {
      const QString line = st.value("add_device").toString();
      status->setText(qrTr("Settings applied. Routes: %1").arg(st.value("routes").toInt()));
      details->setText(qrTr("Scan this code with your phone and run the command on the server:") + "\n" + line);
      if (!code->isVisible() && !line.isEmpty()) {
        code->setPixmap(qrPixmap(line, 420));
        code->setVisible(true);
      }
      closeBtn->setText(qrTr("Done"));
    } else if (s == "invalid") {
      status->setText(qrTr("This QR code does not contain relay settings."));
      details->setText(st.value("message").toString());
    } else if (s == "error") {
      status->setText(qrTr("Could not apply the settings."));
      details->setText(st.value("message").toString());
    } else if (s == "scanning") {
      status->setText(vpn ? qrTr("Show the QR code of your VPN subscription to the driver camera.")
                          : qrTr("Show the QR code of your server to the driver camera."));
      details->setText(qrTr("Hold the phone 15–30 cm from the camera with the screen at full brightness and keep the whole code in view."));
    } else if (s == "stopped") {
      status->setText(qrTr("Scanning stopped."));
      details->setText(qrTr("QR setup works only while the car is off."));
    } else {
      status->setText(qrTr("Starting the camera…"));
      details->clear();
    }
  }

  const bool vpn;
  PreviewView *camera;
  QLabel *status, *details, *code;
  QPushButton *applyBtn, *closeBtn;
  QTimer *timer;
  QElapsedTimer heartbeat;
  QString token;
};

class KeyDialog : public DialogBase {
public:
  explicit KeyDialog(const QString &line, QWidget *parent) : DialogBase(parent) {
    QHBoxLayout *layout = new QHBoxLayout(this);
    layout->setContentsMargins(60, 60, 60, 60);
    layout->setSpacing(60);
    QLabel *code = new QLabel(this);
    code->setPixmap(qrPixmap(line, 900));
    layout->addWidget(code, 0, Qt::AlignCenter);
    QVBoxLayout *panel = new QVBoxLayout();
    QLabel *title = label("font-size: 64px; font-weight: bold;", this);
    title->setText(qrTr("Device key"));
    panel->addWidget(title);
    QLabel *text = label("font-size: 40px; color: #BDBDBD;", this);
    text->setText(qrTr("Scan with your phone and run on the relay server. The key only allows holding the tunnel to one port.") + "\n\n" + line);
    panel->addWidget(text);
    panel->addStretch(1);
    QPushButton *closeBtn = new QPushButton(qrTr("Done"), this);
    QObject::connect(closeBtn, &QPushButton::clicked, this, [this]() { accept(); });
    panel->addWidget(closeBtn);
    layout->addLayout(panel, 1);
  }

  static void run(QWidget *parent) {
    const QString line = addDeviceLine();
    if (line.isEmpty()) return;
    KeyDialog dialog(line, parent);
    dialog.exec();
  }
};

}  // namespace diag_qr
