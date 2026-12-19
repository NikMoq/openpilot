/**
 * Our "comma Connect" settings section: drive statistics and everything of our own server connection
 * (sunnypilot/diag: remote access, server and VPN QR codes, logs to the server, download routes, device key).
 * comma's own Connect (athena, pairing, prime, Firehose) is not used; the UI asks the local connectd.
 *
 * Header-only on purpose: the build compiles only the UI sources listed in compile_commands.json.
 * No Q_OBJECT (no moc for this header): strings go through T() with the "ConnectPanel" context.
 */
#pragma once

#include <algorithm>

#include <QCoreApplication>
#include <QTimer>

#include "selfdrive/ui/qt/util.h"
#include "selfdrive/ui/sunnypilot/qt/diag_channel.h"
#include "selfdrive/ui/sunnypilot/qt/diag_qr.h"
#include "selfdrive/ui/sunnypilot/qt/widgets/controls.h"
#include "selfdrive/ui/sunnypilot/qt/widgets/drive_stats.h"
#include "selfdrive/ui/sunnypilot/ui.h"

class ConnectPanel : public ListWidgetSP {
public:
  static QString T(const char *s) { return QCoreApplication::translate("ConnectPanel", s); }

  explicit ConnectPanel(QWidget *parent = nullptr) : ListWidgetSP(parent, false) {
    // Drive statistics: counted on the device by connectd (sunnypilot/diag/connectd.py).
    DriveStats *stats = new DriveStats;
    stats->setStyleSheet(R"(
      QLabel[type="title"] { font-size: 51px; font-weight: 500; }
      QLabel[type="number"] { font-size: 78px; font-weight: 500; }
      QLabel[type="unit"] { font-size: 51px; font-weight: 300; color: #A0A0A0; }
    )");
    stats->setMinimumHeight(620);
    addItem(stats);

    accessBtn = new ButtonControlSP(T("Remote access"), T("ENABLE"),
      T("Access to this device from your computer through your own server. Set it up with the server QR code below; "
        "a VPN QR code adds a way around operator whitelists. When it is not always on, it turns itself off after the selected time."));
    QObject::connect(accessBtn, &ButtonControlSP::clicked, [=]() {
      if (diag_channel::sessionRemaining() > 0) {
        if (ConfirmationDialog::confirm(T("Turn off remote access now?"), T("Turn Off"), this)) {
          diag_channel::disableSession();
        }
      } else {
        const QStringList options{T("1 hour"), T("4 hours"), T("24 hours")};
        const QString choice = MultiOptionDialog::getSelection(T("Enable remote access for"), options, "", this);
        const int index = options.indexOf(choice);
        if (index >= 0) diag_channel::enableSession(QList<int>{3600, 4 * 3600, 24 * 3600}.at(index));
      }
      refresh();
    });
    addItem(accessBtn);

    serverLabel = new LabelControlSP(T("Relay server"), "",
      T("How the device reaches your server right now. It picks the way by itself: through the VPN first, "
        "then directly (Reality, Hysteria2, XHTTP, gRPC, WebSocket, Shadowsocks, plain SSH)."));
    addItem(serverLabel);

    // What the comma sends to your server by itself (sunnypilot/diag/logpush_mode.py, LogPushMode).
    addItem(new ButtonParamControlSP("LogPushMode", T("Logs to server"),
      T("What the device sends to your server by itself: nothing, drive logs, or logs and road camera video. "
        "Logs go up during the drive; video is recorded only in \"Logs + video\" (about 160 MB per minute of driving) "
        "and is sent when the car is parked. When space runs out, the device deletes video before logs."),
      "", {T("Off"), T("Logs"), T("Logs + video")}, 255));

    vpnBtn = new ButtonControlSP(T("VPN"), T("SETTINGS"),
      T("Servers of your VPN subscription. The device checks them by itself and uses the fastest one that works. "
        "The list is downloaded again from the VPN service every few hours; nothing runs while there is no internet."));
    QObject::connect(vpnBtn, &ButtonControlSP::clicked, [=]() {
      const QList<int> hours{1, 3, 6, 12, 24};
      QStringList options;
      for (int h : hours) options << T("Update the server list every %1 h").arg(h);
      options << T("Update the server list now");
      const QString current = T("Update the server list every %1 h").arg(diag_channel::read().vpn_refresh_h);
      const QString choice = MultiOptionDialog::getSelection(T("VPN servers"), options, current, this);
      const int index = options.indexOf(choice);
      if (index >= 0 && index < hours.size()) diag_channel::requestVpn(hours.at(index), false);
      else if (index == hours.size()) diag_channel::requestVpn(0, true);
      refresh();
    });
    addItem(vpnBtn);

    updatesBtn = new ButtonControlSP(T("Updates (GitHub)"), T("CHANGE"),
      T("How updates are downloaded: directly, through the VPN, through your server, or automatically (through them when they work, otherwise directly)."));
    QObject::connect(updatesBtn, &ButtonControlSP::clicked, [=]() { chooseRoute("updates", T("Updates (GitHub)")); });
    addItem(updatesBtn);

    osmBtn = new ButtonControlSP(T("OSM maps"), T("CHANGE"),
      T("How OSM maps are downloaded: directly, through the VPN, through your server, or automatically."));
    QObject::connect(osmBtn, &ButtonControlSP::clicked, [=]() { chooseRoute("osm", T("OSM maps")); });
    addItem(osmBtn);

    // Both kinds of QR code go to the same scanner; the buttons only tell which code to show.
    qrBtn = new ButtonControlSP(T("Server QR code"), T("SCAN"),
      T("Show the QR code of your server to the driver camera. The settings are applied only after you confirm them. "
        "Available while the car is off."));
    QObject::connect(qrBtn, &ButtonControlSP::clicked, [=]() { diag_qr::ScanDialog::run(this, false); refresh(); });
    addItem(qrBtn);

    vpnQrBtn = new ButtonControlSP(T("VPN QR code"), T("SCAN"),
      T("Show the QR code of your VPN subscription (the one the VPN service shows for its apps) to the driver camera. "
        "Available while the car is off."));
    QObject::connect(vpnQrBtn, &ButtonControlSP::clicked, [=]() { diag_qr::ScanDialog::run(this, true); refresh(); });
    addItem(vpnQrBtn);

    keyBtn = new ButtonControlSP(T("Device key"), T("SHOW"),
      T("Shows the setup_relay.sh add-device command with this device's key as a QR code for your phone."));
    QObject::connect(keyBtn, &ButtonControlSP::clicked, [=]() { diag_qr::KeyDialog::run(this); });
    addItem(keyBtn);

    QTimer *timer = new QTimer(this);
    QObject::connect(timer, &QTimer::timeout, [=]() { refresh(); });
    timer->start(2000);
  }

protected:
  void showEvent(QShowEvent *event) override {
    ListWidgetSP::showEvent(event);
    refresh();
  }

private:
  ButtonControlSP *accessBtn, *vpnBtn, *updatesBtn, *osmBtn, *qrBtn, *vpnQrBtn, *keyBtn;
  LabelControlSP *serverLabel;

  void chooseRoute(const QString &target, const QString &title) {
    const diag_channel::Status s = diag_channel::read();
    QStringList options{T("Direct")};
    if (s.vpn) options << T("Through VPN");
    if (s.own_transport) options << T("Through server");
    if (s.vpn || s.own_transport) options << T("Auto");
    const QString mode = target == "updates" ? s.mode_updates : s.mode_osm;
    QString current = T("Direct");
    if (mode == "auto") current = T("Auto");
    else if (mode == "bridge") current = s.bridge_vpn ? T("Through VPN") : T("Through server");
    const QString choice = MultiOptionDialog::getSelection(title, options, current, this);
    if (choice.isEmpty() || choice == current) return;
    if (choice == T("Direct")) diag_channel::requestRoute(target, "direct", "");
    else if (choice == T("Through VPN")) diag_channel::requestRoute(target, "bridge", "vpn");
    else if (choice == T("Through server")) diag_channel::requestRoute(target, "bridge", "server");
    else diag_channel::requestRoute(target, "auto", s.vpn ? "vpn" : "server");
    refresh();
  }

  void refresh() {
    if (!isVisible()) return;
    const diag_channel::Status s = diag_channel::read();
    auto stateText = [&]() -> QString {
      if (s.state == "connected") return T("connected");
      if (s.state == "connecting") return T("connecting");
      if (s.state == "waiting") return T("retrying");
      if (s.state == "no_device_key") return T("no device key");
      if (s.state == "config_error") return T("configuration error");
      if (s.state == "no_network") return T("no internet");
      return T("off");
    };
    // Always pass a colour: setValue keeps the previous one otherwise.
    const QString green = "#33AB4C", amber = "#DACA25", red = "#C92231", neutral = "#FFFFFF";
    const QString color = s.state == "connected" ? green : (s.state == "connecting" || s.state == "waiting") ? amber :
                          (s.state == "config_error" || s.state == "no_device_key") ? red : neutral;

    if (!s.configured) {
      accessBtn->setText(T("ENABLE"));
      accessBtn->setEnabled(false);
      accessBtn->setValue(T("not set up"), neutral);
    } else if (s.always_on) {
      accessBtn->setText(T("ENABLE"));
      accessBtn->setEnabled(false);
      accessBtn->setValue(T("always on") + " · " + stateText(), color);
    } else if (s.remaining_s > 0) {
      accessBtn->setText(T("TURN OFF"));
      accessBtn->setEnabled(true);
      const QString left = s.remaining_s >= 3600 ? T("%1 h %2 min left").arg(s.remaining_s / 3600).arg((s.remaining_s % 3600) / 60)
                                                 : T("%1 min left").arg(std::max(1, s.remaining_s / 60));
      accessBtn->setValue(stateText() + " · " + left, color);
    } else {
      accessBtn->setText(T("ENABLE"));
      accessBtn->setEnabled(true);
      accessBtn->setValue(T("off"), neutral);
    }

    auto transportName = [&](const QString &t) -> QString {
      if (t == "vpn-subscription") return T("through VPN");
      if (t == "vless-reality") return "Reality";
      if (t == "hysteria2") return "Hysteria2";
      if (t == "vless-xhttp") return "XHTTP";
      if (t == "vless-grpc") return "gRPC";
      if (t == "vless-ws") return "WebSocket";
      if (t == "shadowsocks") return "Shadowsocks";
      return "SSH";
    };
    if (!s.configured) {
      serverLabel->setText(T("not set up"));
    } else if (s.state == "connected") {
      serverLabel->setText(T("connected") + " · " + transportName(s.transport) +
                           (s.via_vpn && !s.vpn_country.isEmpty() ? " " + s.vpn_country : ""));
    } else {
      serverLabel->setText(stateText());
    }

    vpnBtn->setEnabled(s.vpn);
    if (!s.vpn) {
      vpnBtn->setValue(T("not set"), neutral);
    } else if (s.state == "no_network") {
      vpnBtn->setValue(T("no internet"), neutral);
    } else if (s.vpn_kept > 0) {
      QString text = T("%1 servers, %2 selected").arg(s.vpn_servers).arg(s.vpn_kept);
      if (s.via_vpn) text += " · " + T("in use") + (s.vpn_country.isEmpty() ? "" : " " + s.vpn_country);
      vpnBtn->setValue(text, s.via_vpn ? green : neutral);
    } else if (!s.vpn_error.isEmpty() && s.vpn_error != "no_subscription") {
      vpnBtn->setValue(T("error: %1").arg(s.vpn_error), amber);
    } else {
      vpnBtn->setValue(s.running ? T("checking servers") : T("waiting for the channel"), amber);
    }

    // Configured choice plus whether the bridge actually works right now.
    auto showRoute = [&](ButtonControlSP *button, const QString &mode, const QString &effective) {
      const QString through = s.bridge_vpn ? T("through VPN") : T("through server");
      if (mode == "bridge") {
        button->setValue(through + (s.bridge == "up" ? "" : " · " + T("unavailable")), s.bridge == "up" ? green : amber);
      } else if (mode == "auto") {
        button->setValue(T("auto") + " · " + (effective == "bridge" ? through : T("direct")), effective == "bridge" ? green : neutral);
      } else {
        button->setValue(T("direct"), neutral);
      }
      button->setEnabled(s.configured);
    };
    showRoute(updatesBtn, s.mode_updates, s.route_updates);
    showRoute(osmBtn, s.mode_osm, s.route_osm);

    qrBtn->setEnabled(!uiState()->scene.started);
    vpnQrBtn->setEnabled(!uiState()->scene.started);
    const bool has_key = !diag_qr::addDeviceLine().isEmpty();
    keyBtn->setEnabled(has_key);
    keyBtn->setValue(has_key ? "" : T("no device key"), neutral);
  }
};
