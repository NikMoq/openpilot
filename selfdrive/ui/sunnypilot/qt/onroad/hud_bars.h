/**
 * Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.
 *
 * This file is part of sunnypilot and is licensed under the MIT License.
 * See the LICENSE.md file in the root directory for more details.
 */

#pragma once

#include <algorithm>
#include <cmath>
#include <QPainter>
#include <QPainterPath>

#include "common/params.h"

// Two optional HUD bars of sunnypilot 1.0: steering torque (arc at the bottom) and acceleration (left edge).
class HudBars {
public:
  void update(float torque_, float a_ego, bool lat_active_) {
    if (frame++ % 20 == 0) {
      show_torque = params.getBool("TorqueBar");
      show_accel = params.getBool("RocketFuel");
    }
    lat_active = lat_active_;
    torque += (std::clamp(std::isfinite(torque_) ? torque_ : 0.0f, -1.0f, 1.0f) - torque) * 0.33f;
    accel += (a_ego - accel) / 5.0f;
  }

  void draw(QPainter &p, const QRect &rect, int bottom_offset) {
    p.save();
    p.setRenderHint(QPainter::Antialiasing);
    if (show_accel) drawAccel(p, rect);
    if (show_torque) drawTorque(p, rect.adjusted(0, 0, 0, -bottom_offset));
    p.restore();
  }

private:
  void drawAccel(QPainter &p, const QRect &rect) {
    const float part = std::max(0.0f, 0.85f - 0.1f / std::max(std::fabs(accel), 1e-3f));  // up to 85 % of the height
    const int h = part * rect.height() / 2;
    if (h <= 0) return;
    const int mid = rect.top() + rect.height() / 2;
    p.fillRect(QRect(rect.left(), accel > 0 ? mid - h : mid, 28, h), accel > 0 ? QColor(0, 245, 0, 200) : QColor(245, 0, 0, 200));
  }

  void drawTorque(QPainter &p, const QRect &rect) {
    const float used = std::fabs(torque);
    const float radius = 3600, span = 12.0f;  // degrees each way
    const float width = 42 + 60 * std::clamp((used - 0.5f) * 2, 0.0f, 1.0f);
    const QPointF center(rect.center().x(), rect.bottom() - 72 + radius);
    const QRectF circle(center.x() - radius, center.y() - radius, radius * 2, radius * 2);
    auto arc = [&](float to_deg, const QColor &color) {
      QPainterPath path;
      path.arcMoveTo(circle, 90);
      path.arcTo(circle, 90, to_deg);
      p.strokePath(path, QPen(color, width, Qt::SolidLine, Qt::RoundCap));
    };
    const QColor bg(255, 255, 255, lat_active ? 64 : 38);
    QPainterPath back;
    back.arcMoveTo(circle, 90 - span);
    back.arcTo(circle, 90 - span, span * 2);
    p.strokePath(back, QPen(bg, width, Qt::SolidLine, Qt::RoundCap));
    const float hot = std::max(0.0f, used - 0.75f) * 4;  // white to orange near the limit
    // actuators.torque is positive to the left, Qt angles grow to the left from the top as well
    if (used > 0.01f) arc(span * torque, QColor(255, 255 - 140 * hot, 255 - 255 * hot, lat_active ? 230 : 90));
    p.setPen(Qt::NoPen);
    p.setBrush(QColor(182, 182, 182, 230));
    if (used < 0.5f) p.drawEllipse(QPointF(center.x(), rect.bottom() - 72), 12, 12);
  }

  Params params;
  int frame = 0;
  bool show_torque = false, show_accel = false, lat_active = false;
  float torque = 0, accel = 0;
};
