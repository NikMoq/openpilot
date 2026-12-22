/**
 * Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.
 *
 * This file is part of sunnypilot and is licensed under the MIT License.
 * See the LICENSE.md file in the root directory for more details.
 */


#include "selfdrive/ui/sunnypilot/qt/offroad/settings/lateral/blinker_pause_lateral_settings.h"

BlinkerPauseLateralSettings::BlinkerPauseLateralSettings(const QString &param, const QString &title, const QString &description, const QString &icon, QWidget *parent)
    : ExpandableToggleRow(param, title, description, icon, parent) {

  pauseLateralSpeed = new OptionControlSP("BlinkerMinLateralControlSpeed", "", "", "", {0, 255}, 5);
  connect(pauseLateralSpeed, &OptionControlSP::updateLabels, this, &BlinkerPauseLateralSettings::refresh);
  addItem(pauseLateralSpeed);

  reengageDelay = new OptionControlSP("BlinkerLateralReengageDelay", tr("Post-Blinker Delay"),
                                      tr("Delay before lateral control resumes after the turn signal ends."), "", {0, 10}, 1);
  connect(reengageDelay, &OptionControlSP::updateLabels, this, &BlinkerPauseLateralSettings::refresh);
  addItem(reengageDelay);

  refresh();
}

void BlinkerPauseLateralSettings::refresh() {
  const QString option = QString::fromStdString(params.get("BlinkerMinLateralControlSpeed"));
  const bool is_metric = params.getBool("IsMetric");
  const QString unit = is_metric ? "km/h" : "mph";

  pauseLateralSpeed->setLabel(option + " " + unit);
  reengageDelay->setLabel(QString::number(std::atoi(params.get("BlinkerLateralReengageDelay").c_str())) + " " + tr("s"));
}
