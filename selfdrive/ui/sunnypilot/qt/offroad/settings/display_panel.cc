/**
 * Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.
 *
 * This file is part of sunnypilot and is licensed under the MIT License.
 * See the LICENSE.md file in the root directory for more details.
 */

#include "selfdrive/ui/sunnypilot/qt/offroad/settings/display_panel.h"

DisplayPanel::DisplayPanel(QWidget *parent) : QWidget(parent) {
  main_layout = new QStackedLayout(this);
  ListWidgetSP *list = new ListWidgetSP(this, false);

  sunnypilotScreen = new QWidget(this);
  QVBoxLayout* vlayout = new QVBoxLayout(sunnypilotScreen);
  vlayout->setContentsMargins(50, 20, 50, 20);

  // Onroad Screen Off/Brightness
  onroadScreenBrightnessControl = new OnroadScreenBrightnessControl(
    "OnroadScreenOffControl",
    tr("Onroad Screen: Reduced Brightness"),
    tr("Turn off device screen or reduce brightness after driving starts. "
       "It automatically brightens again when screen is touched or a visible alert is displayed."),
    "",
    this);
  list->addItem(onroadScreenBrightnessControl);
  list->addItem(horizontal_line());

  // Global Brightness
  brightness = new Brightness();
  connect(brightness, &OptionControlSP::updateLabels, brightness, &Brightness::refresh);
  list->addItem(brightness);
  list->addItem(horizontal_line());

  // Sidebar temperature field
  auto *sidebarTemperatureMode = new ButtonParamControlSP(
    "SidebarTemperatureMode", tr("Sidebar Temperature"),
    tr("Choose what the sidebar temperature field displays."), "",
    {tr("Status"), tr("CPU"), tr("GPU"), tr("RAM"), tr("Maximum")}, 210);
  list->addItem(sidebarTemperatureMode);
  list->addItem(horizontal_line());

  // Interactivity Timeout
  interactivityTimeout =  new OptionControlSP("InteractivityTimeout", tr("Interactivity Timeout"),
                                   tr("Apply a custom timeout for settings UI."
                                      "\nThis is the time after which settings UI closes automatically if user is not interacting with the screen."),
                                   "", {0, 120}, 10, true, nullptr, false);

  connect(interactivityTimeout, &OptionControlSP::updateLabels, [=]() {
    refresh();
  });
  list->addItem(interactivityTimeout);

  list->addItem(horizontal_line());

  // Screen saver
  list->addItem(new ParamControlSP("ScreenSaverEnabled", tr("Screen Saver"),
    tr("When parked, show a moving logo before the screen turns off."), "", this));
  screenSaverTimeout = new OptionControlSP("ScreenSaverTimeout", tr("Screen Saver Time"),
    tr("How long the screen saver runs before the screen turns off."), "", {60, 600}, 60);
  connect(screenSaverTimeout, &OptionControlSP::updateLabels, [=]() { refresh(); });
  list->addItem(screenSaverTimeout);

  sunnypilotScroller = new ScrollViewSP(list, this);
  vlayout->addWidget(sunnypilotScroller);
  main_layout->addWidget(sunnypilotScreen);
}

void DisplayPanel::showEvent(QShowEvent *event) {
  QWidget::showEvent(event);
  refresh();
}

void DisplayPanel::refresh() {
  onroadScreenBrightnessControl->refresh();
  screenSaverTimeout->setLabel(QString::number(std::max(60, std::atoi(params.get("ScreenSaverTimeout").c_str())) / 60) + " " + tr("min"));

  QString timeoutValue = QString::fromStdString(params.get("InteractivityTimeout"));
  if (timeoutValue == "0" || timeoutValue.isEmpty()) {
    interactivityTimeout->setLabel(tr("Default"));
  } else {
    interactivityTimeout->setLabel(timeoutValue + tr("s"));
  }
}
