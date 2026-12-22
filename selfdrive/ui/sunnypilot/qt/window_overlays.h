/**
 * Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.
 *
 * This file is part of sunnypilot and is licensed under the MIT License.
 * See the LICENSE.md file in the root directory for more details.
 */

#pragma once

#include <QElapsedTimer>
#include <QMouseEvent>
#include <QPainter>
#include <QRandomGenerator>
#include <QTimer>
#include <QTouchEvent>
#include <QWidget>

#include "common/params.h"
#include "selfdrive/ui/sunnypilot/ui.h"

// Parked: a moving logo for ScreenSaverTimeout seconds, then the screen turns off as usual.
class ScreenSaver : public QWidget {
public:
  explicit ScreenSaver(QWidget *parent) : QWidget(parent) {
    hide();
    timer.setInterval(50);
    QObject::connect(&timer, &QTimer::timeout, this, [this]() { step(); });
  }

  // On the interactive timeout. True when the saver took over and the screen must stay on.
  bool start() {
    if (isVisible() || uiState()->scene.ignition || !params.getBool("ScreenSaverEnabled")) {
      stop();
      return false;
    }
    setGeometry(parentWidget()->rect());
    device()->resetInteractiveTimeout(std::max(60, std::atoi(params.get("ScreenSaverTimeout").c_str())));
    timer.start();
    show();
    raise();
    return true;
  }

  void stop() {
    timer.stop();
    hide();
  }

private:
  void step() {
    if (uiState()->scene.ignition) return stop();
    pos += speed;
    if (pos.x() < 0 || pos.x() + logo.width() > width()) bounce(speed.rx(), pos.rx(), width() - logo.width());
    if (pos.y() < 0 || pos.y() + logo.height() > height()) bounce(speed.ry(), pos.ry(), height() - logo.height());
    update();
  }

  void bounce(qreal &v, qreal &x, int max) {
    v = -v;
    x = std::clamp<qreal>(x, 0, std::max(0, max));
    hue = (hue + 120 + QRandomGenerator::global()->bounded(120)) % 360;
  }

  void paintEvent(QPaintEvent *) override {
    QPainter p(this);
    p.fillRect(rect(), Qt::black);
    p.setFont(InterFont(180, QFont::Bold));
    logo = p.fontMetrics().boundingRect("sunnypilot").size();
    p.setPen(QColor::fromHsv(hue, 255, 255));
    p.drawText(QRectF(pos, QSizeF(logo.width() + 40, logo.height())), Qt::AlignLeft | Qt::AlignVCenter, "sunnypilot");
  }

  Params params;
  QTimer timer;
  QPointF pos{100, 100}, speed{15, 10};
  QSize logo{900, 200};
  int hue = 150;
};

// "UI Debug Mode": screen updates per second and touch points. Never takes input.
class DebugOverlay : public QWidget {
public:
  explicit DebugOverlay(QWidget *parent) : QWidget(parent) {
    setAttribute(Qt::WA_TransparentForMouseEvents);
    hide();
    clock.start();
    QObject::connect(uiState(), &UIState::uiUpdate, this, [this](const UIState &) { tick(); });
  }

  void touch(QEvent *event) {
    if (!isVisible()) return;
    if (auto *t = dynamic_cast<QTouchEvent *>(event)) {
      if (!t->touchPoints().isEmpty()) point = mapFromGlobal(t->touchPoints().first().screenPos().toPoint());
    } else if (auto *m = dynamic_cast<QMouseEvent *>(event)) {
      point = mapFromGlobal(m->globalPos());
    }
  }

private:
  void tick() {
    ++frames;
    if (clock.elapsed() < 1000) return;
    rate = frames * 1000.0 / clock.restart();
    frames = 0;
    const bool on = params.getBool("ShowDebugInfo");
    if (on) {
      setGeometry(parentWidget()->rect());
      raise();
    }
    setVisible(on);
    update();
  }

  void paintEvent(QPaintEvent *) override {
    QPainter p(this);
    p.setRenderHint(QPainter::Antialiasing);
    p.setFont(InterFont(40));
    p.setPen(QColor(0, 255, 0));
    p.drawText(20, 50, QString("%1 Hz   %2, %3").arg(rate, 0, 'f', 1).arg(point.x()).arg(point.y()));
    if (!point.isNull()) {
      p.setPen(Qt::NoPen);
      p.setBrush(QColor(255, 0, 0, 150));
      p.drawEllipse(point, 25, 25);
    }
  }

  Params params;
  QElapsedTimer clock;
  QPoint point;
  double rate = 0;
  int frames = 0;
};
