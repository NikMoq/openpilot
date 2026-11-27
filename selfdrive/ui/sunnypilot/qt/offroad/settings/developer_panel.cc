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

  // Remote diagnostics: owner SSH access through the owner's relay server and the
  // download bridge. Set up once with diagctl (docs/REMOTE_DIAG.md); this panel
  // only shows the state and starts/stops a time-limited session.
  diagAccessBtn = new ButtonControlSP(tr("Remote access"), tr("ENABLE"),
    tr("SSH access to this device through your own relay server, resistant to DPI and blocking. "
       "Set it up once with diagctl setup (docs/REMOTE_DIAG.md). The channel turns itself off when the selected time ends."));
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
    tr("Transports are tried in order: VLESS Reality, Hysteria2, XHTTP, gRPC, WebSocket, Shadowsocks-2022, CDN, plain SSH."));
  addItem(diagServerLabel);

  diagUpdatesLabel = new LabelControlSP(tr("Updates (GitHub)"), "",
    tr("In restricted regions updates can be downloaded through the relay: diagctl route updates direct|bridge|auto."));
  addItem(diagUpdatesLabel);

  diagOsmLabel = new LabelControlSP(tr("OSM maps"), "",
    tr("In restricted regions OSM maps can be downloaded through the relay: diagctl route osm direct|bridge|auto."));
  addItem(diagOsmLabel);

  // Relay settings from a QR code shown to the driver camera; applied only after confirmation.
  diagQrBtn = new ButtonControlSP(tr("Set up by QR"), tr("SCAN"),
    tr("Show the QR code printed by setup_relay.sh export --qr to the driver camera. The settings are applied only after you confirm them. "
       "Available while the car is off."));
  connect(diagQrBtn, &ButtonControlSP::clicked, [=]() {
    diag_qr::ScanDialog::run(this);
    refreshDiag();
  });
  addItem(diagQrBtn);

  diagKeyBtn = new ButtonControlSP(tr("Device key"), tr("SHOW"),
    tr("Shows the setup_relay.sh add-device command with this device's key as a QR code for your phone."));
  connect(diagKeyBtn, &ButtonControlSP::clicked, [=]() { diag_qr::KeyDialog::run(this); });
  addItem(diagKeyBtn);

  diagTimer = new QTimer(this);
  connect(diagTimer, &QTimer::timeout, this, &DeveloperPanelSP::refreshDiag);
  diagTimer->start(2000);

  QObject::connect(uiState(), &UIState::offroadTransition, this, &DeveloperPanelSP::updateToggles);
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

  QString server = s.configured ? tr("routes: %1").arg(s.relays) : tr("not set up");
  if (!s.transport.isEmpty() && s.state == "connected") server += " · " + s.transport;
  diagServerLabel->setText(server);

  // Effective route per destination; colour shows whether the bridge actually works.
  auto showRoute = [&](LabelControlSP *label, const QString &route) {
    if (route == "bridge" && s.bridge == "up") label->setValue(tr("via bridge"), green);
    else if (route == "bridge") label->setValue(tr("bridge down"), amber);
    else label->setValue(tr("direct"), neutral);
  };
  showRoute(diagUpdatesLabel, s.route_updates);
  showRoute(diagOsmLabel, s.route_osm);

  diagQrBtn->setEnabled(!uiState()->scene.started);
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
