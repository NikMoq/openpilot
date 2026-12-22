/**
 * Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.
 *
 * This file is part of sunnypilot and is licensed under the MIT License.
 * See the LICENSE.md file in the root directory for more details.
 */
#include "selfdrive/ui/sunnypilot/qt/offroad/settings/developer_panel.h"

#include <algorithm>

#include <QJsonDocument>
#include <QJsonObject>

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

  // Navigation of openpilot 1.0: instructions on the driving screen
  navigationToggle = new ParamControlSP("NavigationEnabled", tr("Navigation (alpha)"),
    tr("Shows turns, distance and time to the destination on the driving screen. Needs internet. It does not steer and does not change speed."), "", this);
  addItem(navigationToggle);
  QObject::connect(navigationToggle, &ParamControlSP::toggleFlipped, this, [=](bool) { refreshNavigation(); });

  navDestinationBtn = new ButtonControlSP(tr("Destination"), tr("SET"),
    tr("Address (Latin letters are understood: moskva tverskaya 1) or coordinates: 55.7558, 37.6173. The address and position are sent to map services. The destination is cleared after the drive."));
  QObject::connect(navDestinationBtn, &ButtonControlSP::clicked, [=]() {
    if (!params.get("NavDestination").empty()) {
      params.remove("NavDestination");
    } else {
      const QString query = InputDialog::getText(tr("Destination"), this, tr("Address or coordinates"), false, 3).trimmed();
      if (!query.isEmpty()) {
        params.put("NavDestination", QJsonDocument(QJsonObject{{"query", query}}).toJson(QJsonDocument::Compact).toStdString());
      }
    }
    refreshNavigation();
  });
  addItem(navDestinationBtn);

  QTimer *navTimer = new QTimer(this);
  QObject::connect(navTimer, &QTimer::timeout, this, [=]() { if (isVisible()) refreshNavigation(); });
  navTimer->start(2000);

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

  QObject::connect(uiState(), &UIState::offroadTransition, this, &DeveloperPanelSP::updateToggles);
}

void DeveloperPanelSP::refreshNavigation() {
  const QJsonObject destination = QJsonDocument::fromJson(QByteArray::fromStdString(params.get("NavDestination"))).object();
  navDestinationBtn->setEnabled(params.getBool("NavigationEnabled"));
  navDestinationBtn->setText(destination.isEmpty() ? tr("SET") : tr("CLEAR"));
  QString value;
  if (destination.contains("error")) value = tr("address not found");
  else if (destination.contains("query")) value = destination["query"].toString();
  else if (!destination.isEmpty()) value = destination["name"].toString();
  navDestinationBtn->setValue(value.size() > 32 ? value.left(31) + "…" : value);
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
  refreshNavigation();
}
