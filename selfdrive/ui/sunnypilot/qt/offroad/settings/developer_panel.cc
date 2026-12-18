/**
 * Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.
 *
 * This file is part of sunnypilot and is licensed under the MIT License.
 * See the LICENSE.md file in the root directory for more details.
 */
#include "selfdrive/ui/sunnypilot/qt/offroad/settings/developer_panel.h"

#include <algorithm>

#include "selfdrive/ui/sunnypilot/qt/diag_channel.h"
#include "selfdrive/ui/sunnypilot/qt/diag_qr.h"
#include "selfdrive/ui/sunnypilot/qt/widgets/external_storage.h"

DeveloperPanelSP::DeveloperPanelSP(SettingsWindow *parent) : DeveloperPanel(parent) {

  #ifndef __APPLE__
  addItem(new ExternalStorageControl());
  #endif

  // Advanced Controls Toggle
  showAdvancedControls = new ParamControlSP("ShowAdvancedControls", tr("Show Advanced Controls"), tr("Toggle visibility of advanced sunnypilot controls.\nThis only toggles the visibility of the controls; it does not toggle the actual control enabled/disabled state."), "");
  addItem(showAdvancedControls);

  QObject::connect(showAdvancedControls, &ParamControlSP::toggleFlipped, this, [=](bool) {
    AbstractControlSP::UpdateAllAdvancedControls();
    updateToggles(!uiState()->scene.started);
  });
  showAdvancedControls->showDescription();

  // Github Runner Toggle
  enableGithubRunner = new ParamControlSP("EnableGithubRunner", tr("Enable GitHub runner service"), tr("Enables or disables the github runner service."), "", this, true);
  addItem(enableGithubRunner);

  // Copyparty Toggle
  enableCopyparty = new ParamControlSP("EnableCopyparty", tr("Enable Copyparty service"), tr("Copyparty is a very capable file server, you can use it to download your routes, view your logs and even make some edits on some files from your browser. Requires you to connect to your comma locally via it's IP."), "", this, false);
  addItem(enableCopyparty);

  // Quickboot Mode Toggle
  prebuiltToggle = new ParamControlSP("QuickBootToggle", tr("Enable Quickboot Mode"), tr(""), "", this, true);
  addItem(prebuiltToggle);

  QObject::connect(prebuiltToggle, &ParamControl::toggleFlipped, [=](bool state) {
    QString prebuiltPath = "/data/openpilot/prebuilt";
    state ? QFile(prebuiltPath).open(QIODevice::WriteOnly) : QFile::remove(prebuiltPath);
    prebuiltToggle->refresh();
  });
  prebuiltToggle->setVisible(false);

  // Error log button
  errorLogBtn = new ButtonControlSP(tr("Error Log"), tr("VIEW"), tr("View the error log for sunnypilot crashes."));
  connect(errorLogBtn, &ButtonControlSP::clicked, [=]() {
    QFileInfo file("/data/community/crashes/error.log");
    QString text;
    if (file.exists()) {
      const bool russian = Params().get("LanguageSetting") == "main_ru";
      text = "<b>" + file.lastModified().toString(russian ? "dd.MM.yyyy HH:mm:ss " : "dd-MMM-yyyy hh:mm:ss ").toUpper() + "</b><br><br>";
    }
    text += QString::fromStdString(util::read_file("/data/community/crashes/error.log"));
    ConfirmationDialog::rich(text, this);
  });
  addItem(errorLogBtn);

  // Remote access: owner SSH access through the owner's relay server (optionally through a VPN
  // subscription) and downloads through it. Set up with the two QR codes below.
  diagAccessBtn = new ButtonControlSP(tr("Remote access"), tr("ENABLE"),
    tr("Access to this device from your computer through your own server. Set it up with the server QR code below; "
       "a VPN QR code adds a way around operator whitelists. When it is not always on, it turns itself off after the selected time."));
  connect(diagAccessBtn, &ButtonControlSP::clicked, [=]() {
    if (diag_channel::sessionRemaining() > 0) {
      if (ConfirmationDialog::confirm(tr("Turn off remote access now?"), tr("Turn Off"), this)) {
        diag_channel::disableSession();
      }
    } else {
      const QStringList options{tr("1 hour"), tr("4 hours"), tr("24 hours")};
      const QString choice = MultiOptionDialog::getSelection(tr("Enable remote access for"), options, "", this);
      const int index = options.indexOf(choice);
      if (index >= 0) {
        diag_channel::enableSession(QList<int>{3600, 4 * 3600, 24 * 3600}.at(index));
      }
    }
    refreshDiag();
  });
  addItem(diagAccessBtn);

  diagServerLabel = new LabelControlSP(tr("Relay server"), "",
    tr("How the device reaches your server right now. It picks the way by itself: through the VPN first, "
       "then directly (Reality, Hysteria2, XHTTP, gRPC, WebSocket, Shadowsocks, plain SSH)."));
  addItem(diagServerLabel);

  diagVpnBtn = new ButtonControlSP(tr("VPN"), tr("SETTINGS"),
    tr("Servers of your VPN subscription. The device checks them by itself and uses the fastest one that works. "
       "The list is downloaded again from the VPN service every few hours; nothing runs while there is no internet."));
  connect(diagVpnBtn, &ButtonControlSP::clicked, [=]() {
    const QList<int> hours{1, 3, 6, 12, 24};
    QStringList options;
    for (int h : hours) options << tr("Update the server list every %1 h").arg(h);
    options << tr("Update the server list now");
    const QString current = tr("Update the server list every %1 h").arg(diag_channel::read().vpn_refresh_h);
    const QString choice = MultiOptionDialog::getSelection(tr("VPN servers"), options, current, this);
    const int index = options.indexOf(choice);
    if (index >= 0 && index < hours.size()) diag_channel::requestVpn(hours.at(index), false);
    else if (index == hours.size()) diag_channel::requestVpn(0, true);
    refreshDiag();
  });
  addItem(diagVpnBtn);

  // Both kinds of QR code go to the same scanner; the buttons only tell which code to show.
  diagQrBtn = new ButtonControlSP(tr("Server QR code"), tr("SCAN"),
    tr("Show the QR code of your server to the driver camera. The settings are applied only after you confirm them. "
       "Available while the car is off."));
  connect(diagQrBtn, &ButtonControlSP::clicked, [=]() {
    diag_qr::ScanDialog::run(this, false);
    refreshDiag();
  });
  addItem(diagQrBtn);

  diagVpnQrBtn = new ButtonControlSP(tr("VPN QR code"), tr("SCAN"),
    tr("Show the QR code of your VPN subscription (the one the VPN service shows for its apps) to the driver camera. "
       "Available while the car is off."));
  connect(diagVpnQrBtn, &ButtonControlSP::clicked, [=]() {
    diag_qr::ScanDialog::run(this, true);
    refreshDiag();
  });
  addItem(diagVpnQrBtn);

  // What the comma sends to your server by itself (sunnypilot/diag/logpush_mode.py, LogPushMode).
  addItem(new ButtonParamControlSP("LogPushMode", tr("Logs to server"),
    tr("What the device sends to your server by itself: nothing, drive logs, or logs and road camera video. "
       "Video is recorded only in \"Logs + video\" (about 160 MB per minute of driving) and is sent after the logs."),
    "", {tr("Off"), tr("Logs"), tr("Logs + video")}, 255));

  diagUpdatesBtn = new ButtonControlSP(tr("Updates (GitHub)"), tr("CHANGE"),
    tr("How updates are downloaded: directly, through the VPN, through your server, or automatically (through them when they work, otherwise directly)."));
  connect(diagUpdatesBtn, &ButtonControlSP::clicked, [=]() { chooseRoute("updates", tr("Updates (GitHub)")); });
  addItem(diagUpdatesBtn);

  diagOsmBtn = new ButtonControlSP(tr("OSM maps"), tr("CHANGE"),
    tr("How OSM maps are downloaded: directly, through the VPN, through your server, or automatically."));
  connect(diagOsmBtn, &ButtonControlSP::clicked, [=]() { chooseRoute("osm", tr("OSM maps")); });
  addItem(diagOsmBtn);

  diagKeyBtn = new ButtonControlSP(tr("Device key"), tr("SHOW"),
    tr("Shows the setup_relay.sh add-device command with this device's key as a QR code for your phone."));
  connect(diagKeyBtn, &ButtonControlSP::clicked, [=]() { diag_qr::KeyDialog::run(this); });
  addItem(diagKeyBtn);

  diagTimer = new QTimer(this);
  connect(diagTimer, &QTimer::timeout, this, &DeveloperPanelSP::refreshDiag);
  diagTimer->start(2000);

  QObject::connect(uiState(), &UIState::offroadTransition, this, &DeveloperPanelSP::updateToggles);
}

void DeveloperPanelSP::chooseRoute(const QString &target, const QString &title) {
  const diag_channel::Status s = diag_channel::read();
  QStringList options{tr("Direct")};
  if (s.vpn) options << tr("Through VPN");
  if (s.own_transport) options << tr("Through server");
  if (s.vpn || s.own_transport) options << tr("Auto");
  const QString mode = target == "updates" ? s.mode_updates : s.mode_osm;
  QString current = tr("Direct");
  if (mode == "auto") current = tr("Auto");
  else if (mode == "bridge") current = s.bridge_vpn ? tr("Through VPN") : tr("Through server");
  const QString choice = MultiOptionDialog::getSelection(title, options, current, this);
  if (choice.isEmpty() || choice == current) return;
  if (choice == tr("Direct")) diag_channel::requestRoute(target, "direct", "");
  else if (choice == tr("Through VPN")) diag_channel::requestRoute(target, "bridge", "vpn");
  else if (choice == tr("Through server")) diag_channel::requestRoute(target, "bridge", "server");
  else diag_channel::requestRoute(target, "auto", s.vpn ? "vpn" : "server");
  refreshDiag();
}

void DeveloperPanelSP::refreshDiag() {
  if (!isVisible()) return;
  const diag_channel::Status s = diag_channel::read();
  auto stateText = [&]() -> QString {
    if (s.state == "connected") return tr("connected");
    if (s.state == "connecting") return tr("connecting");
    if (s.state == "waiting") return tr("retrying");
    if (s.state == "no_device_key") return tr("no device key");
    if (s.state == "config_error") return tr("configuration error");
    if (s.state == "no_network") return tr("no internet");
    return tr("off");
  };
  // Always pass a colour: setValue keeps the previous one otherwise.
  const QString green = "#33AB4C", amber = "#DACA25", red = "#C92231", neutral = "#FFFFFF";
  const QString color = s.state == "connected" ? green : (s.state == "connecting" || s.state == "waiting") ? amber :
                        (s.state == "config_error" || s.state == "no_device_key") ? red : neutral;

  if (!s.configured) {
    diagAccessBtn->setText(tr("ENABLE"));
    diagAccessBtn->setEnabled(false);
    diagAccessBtn->setValue(tr("not set up"), neutral);
  } else if (s.always_on) {
    diagAccessBtn->setText(tr("ENABLE"));
    diagAccessBtn->setEnabled(false);
    diagAccessBtn->setValue(tr("always on") + " · " + stateText(), color);
  } else if (s.remaining_s > 0) {
    diagAccessBtn->setText(tr("TURN OFF"));
    diagAccessBtn->setEnabled(true);
    const QString left = s.remaining_s >= 3600 ? tr("%1 h %2 min left").arg(s.remaining_s / 3600).arg((s.remaining_s % 3600) / 60)
                                               : tr("%1 min left").arg(std::max(1, s.remaining_s / 60));
    diagAccessBtn->setValue(stateText() + " · " + left, color);
  } else {
    diagAccessBtn->setText(tr("ENABLE"));
    diagAccessBtn->setEnabled(true);
    diagAccessBtn->setValue(tr("off"), neutral);
  }

  auto transportName = [&](const QString &t) -> QString {
    if (t == "vpn-subscription") return tr("through VPN");
    if (t == "vless-reality") return "Reality";
    if (t == "hysteria2") return "Hysteria2";
    if (t == "vless-xhttp") return "XHTTP";
    if (t == "vless-grpc") return "gRPC";
    if (t == "vless-ws") return "WebSocket";
    if (t == "shadowsocks") return "Shadowsocks";
    return "SSH";
  };
  if (!s.configured) {
    diagServerLabel->setText(tr("not set up"));
  } else if (s.state == "connected") {
    diagServerLabel->setText(tr("connected") + " · " + transportName(s.transport) +
                             (s.via_vpn && !s.vpn_country.isEmpty() ? " " + s.vpn_country : ""));
  } else {
    diagServerLabel->setText(stateText());
  }

  diagVpnBtn->setEnabled(s.vpn);
  if (!s.vpn) {
    diagVpnBtn->setValue(tr("not set"), neutral);
  } else if (s.state == "no_network") {
    diagVpnBtn->setValue(tr("no internet"), neutral);
  } else if (s.vpn_kept > 0) {
    QString text = tr("%1 servers, %2 selected").arg(s.vpn_servers).arg(s.vpn_kept);
    if (s.via_vpn) text += " · " + tr("in use") + (s.vpn_country.isEmpty() ? "" : " " + s.vpn_country);
    diagVpnBtn->setValue(text, s.via_vpn ? green : neutral);
  } else if (!s.vpn_error.isEmpty() && s.vpn_error != "no_subscription") {
    diagVpnBtn->setValue(tr("error: %1").arg(s.vpn_error), amber);
  } else {
    diagVpnBtn->setValue(s.running ? tr("checking servers") : tr("waiting for the channel"), amber);
  }

  // Configured choice plus whether the bridge actually works right now.
  auto showRoute = [&](ButtonControlSP *button, const QString &mode, const QString &effective) {
    const QString through = s.bridge_vpn ? tr("through VPN") : tr("through server");
    if (mode == "bridge") {
      button->setValue(through + (s.bridge == "up" ? "" : " · " + tr("unavailable")), s.bridge == "up" ? green : amber);
    } else if (mode == "auto") {
      button->setValue(tr("auto") + " · " + (effective == "bridge" ? through : tr("direct")), effective == "bridge" ? green : neutral);
    } else {
      button->setValue(tr("direct"), neutral);
    }
    button->setEnabled(s.configured);
  };
  showRoute(diagUpdatesBtn, s.mode_updates, s.route_updates);
  showRoute(diagOsmBtn, s.mode_osm, s.route_osm);

  diagQrBtn->setEnabled(!uiState()->scene.started);
  diagVpnQrBtn->setEnabled(!uiState()->scene.started);
  const bool has_key = !diag_qr::addDeviceLine().isEmpty();
  diagKeyBtn->setEnabled(has_key);
  diagKeyBtn->setValue(has_key ? "" : tr("no device key"), neutral);
}

void DeveloperPanelSP::updateToggles(bool offroad) {
  bool disable_updates = params.getBool("DisableUpdates");
  bool is_release = params.getBool("IsReleaseBranch") || params.getBool("IsReleaseSpBranch");
  bool is_tested = params.getBool("IsTestedBranch");
  bool is_development = params.getBool("IsDevelopmentBranch");

  prebuiltToggle->setVisible(!is_release && !is_tested && !is_development);
  prebuiltToggle->setEnabled(disable_updates);
  params.putBool("QuickBootToggle", QFile::exists("/data/openpilot/prebuilt"));
  prebuiltToggle->refresh();

  prebuiltToggle->setDescription(disable_updates
    ? tr("When toggled on, this creates a prebuilt file to allow accelerated boot times. When toggled off, "
         "it immediately removes the prebuilt file so compilation of locally edited cpp files can be made. "
         "<br><br><b>To edit C++ files locally on device, you MUST first turn off this toggle so the changes can recompile.</b>")
    : tr("Quickboot mode requires updates to be disabled.<br>Enable 'Disable Updates' in the Software panel first."));
  prebuiltToggle->showDescription();

  enableGithubRunner->setVisible(!is_release);
  errorLogBtn->setVisible(!is_release);
  showAdvancedControls->setEnabled(true);

  joystickToggle->setVisible(!is_release);
  longManeuverToggle->setVisible(!is_release);
}

void DeveloperPanelSP::showEvent(QShowEvent *event) {
  DeveloperPanel::showEvent(event);
  AbstractControlSP::UpdateAllAdvancedControls();
  updateToggles(!uiState()->scene.started);
  refreshDiag();
}
