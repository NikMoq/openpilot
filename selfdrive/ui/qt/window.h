#pragma once

#include <QStackedLayout>
#include <QWidget>

#include "selfdrive/ui/qt/home.h"
#include "selfdrive/ui/qt/offroad/onboarding.h"
#include "selfdrive/ui/qt/offroad/settings.h"

#ifdef SUNNYPILOT
#include "selfdrive/ui/sunnypilot/ui.h"
#include "selfdrive/ui/sunnypilot/qt/window_overlays.h"
#endif

class MainWindow : public QWidget {
  Q_OBJECT

public:
  explicit MainWindow(QWidget *parent = 0) : MainWindow(parent, nullptr, nullptr) {}

protected:
  explicit MainWindow(QWidget *parent, HomeWindow *hw = nullptr, SettingsWindow *sw = nullptr);
  HomeWindow *homeWindow;
  SettingsWindow *settingsWindow;
  virtual void closeSettings();

private:
  bool eventFilter(QObject *obj, QEvent *event) override;
  void openSettings(int index = 0, const QString &param = "");

  QStackedLayout *main_layout;
  OnboardingWindow *onboardingWindow;
#ifdef SUNNYPILOT
  ScreenSaver *screenSaver = nullptr;
  DebugOverlay *debugOverlay = nullptr;
#endif
};
