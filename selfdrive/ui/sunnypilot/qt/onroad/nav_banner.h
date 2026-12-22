/**
 * Turn instruction of navd (openpilot 1.0 navigation) under the current speed: arrow, distance, text, time left.
 * Display only. Header-only: the build compiles the UI sources listed in compile_commands.json.
 */
#pragma once

#include <algorithm>
#include <cmath>

#include <QCoreApplication>
#include <QPainter>
#include <QPainterPath>

#include "selfdrive/ui/sunnypilot/ui.h"

class NavBanner {
public:
  static QString T(const char *s) { return QCoreApplication::translate("NavBanner", s); }

  void update(const SubMaster &sm, bool is_metric) {
    visible = sm.alive("navInstruction") && sm.valid("navInstruction");
    if (!visible) return;
    const auto nav = sm["navInstruction"].getNavInstruction();
    set(QString::fromStdString(nav.getManeuverType()), QString::fromStdString(nav.getManeuverModifier()),
        QString::fromStdString(nav.getManeuverPrimaryText()), QString::fromStdString(nav.getManeuverSecondaryText()),
        nav.getManeuverDistance(), nav.getDistanceRemaining(), nav.getTimeRemaining(), is_metric);
  }

  void set(const QString &type_, const QString &modifier_, const QString &primary_, const QString &secondary_,
           float maneuver_m, float remaining_m, float remaining_s, bool is_metric) {
    visible = true;
    type = type_;
    modifier = modifier_;
    text = secondary_.isEmpty() ? primary_ : primary_ + " · " + secondary_;
    distance = formatDistance(maneuver_m, is_metric);
    const int minutes = std::max(1, (int)std::lround(std::max(0.0f, remaining_s) / 60));
    const QString left = minutes < 60 ? T("%1 min").arg(minutes) : T("%1 h %2 min").arg(minutes / 60).arg(minutes % 60);
    eta = left + " · " + formatDistance(remaining_m, is_metric);
  }

  void draw(QPainter &p, const QRect &surface) {
    if (!visible) return;
    p.save();
    p.setRenderHint(QPainter::Antialiasing);
    const QRect box(surface.center().x() - 390, surface.top() + 330, 780, 150);
    p.setPen(Qt::NoPen);
    p.setBrush(QColor(0, 0, 0, 150));
    p.drawRoundedRect(box, 24, 24);
    drawArrow(p, QPointF(box.left() + 80, box.center().y()));

    p.setPen(Qt::white);
    p.setFont(InterFont(60, QFont::Bold));
    p.drawText(QRect(box.left() + 160, box.top() + 8, 300, 76), Qt::AlignLeft | Qt::AlignVCenter, distance);
    const int eta_left = box.left() + 160 + p.fontMetrics().horizontalAdvance(distance) + 16;
    p.setPen(QColor(255, 255, 255, 180));
    p.setFont(InterFont(38, QFont::DemiBold));
    p.drawText(QRect(eta_left, box.top() + 8, box.right() - 24 - eta_left, 76), Qt::AlignRight | Qt::AlignVCenter, eta);
    p.setPen(Qt::white);
    p.setFont(InterFont(42, QFont::DemiBold));
    const int width = box.width() - 184;
    p.drawText(QRect(box.left() + 160, box.top() + 82, width, 58), Qt::AlignLeft | Qt::AlignVCenter,
               p.fontMetrics().elidedText(text, Qt::ElideRight, width));
    p.restore();
  }

private:
  static QString formatDistance(float meters, bool is_metric) {
    meters = std::max(0.0f, meters);
    if (is_metric) {
      if (meters < 995) return T("%1 m").arg((int)std::lround(meters / 10) * 10);
      return T("%1 km").arg(meters / 1000, 0, 'f', meters < 99950 ? 1 : 0);
    }
    if (meters < 300) return T("%1 ft").arg((int)std::lround(meters * 3.28084f / 50) * 50);
    return T("%1 mi").arg(meters / 1609.344f, 0, 'f', 1);
  }

  void drawArrow(QPainter &p, const QPointF &c) const {
    p.setPen(QPen(QColor(72, 235, 132), 14, Qt::SolidLine, Qt::RoundCap, Qt::RoundJoin));
    p.setBrush(Qt::NoBrush);
    if (type == "arrive") {
      p.drawEllipse(c, 34, 34);
      p.setBrush(QColor(72, 235, 132));
      p.drawEllipse(c, 8, 8);
      return;
    }
    const bool left = modifier.contains("left");
    if (modifier == "uturn") {
      QPainterPath path(c + QPointF(26, 42));
      path.lineTo(c + QPointF(26, -10));
      path.arcTo(QRectF(c.x() - 26, c.y() - 36, 52, 52), 0, 180);
      path.lineTo(c + QPointF(-26, 26));
      p.drawPath(path);
      p.drawPolyline(QPolygonF({c + QPointF(-46, 8), c + QPointF(-26, 30), c + QPointF(-6, 8)}));
      return;
    }
    double angle = 0;  // of the second half of the arrow, clockwise from straight ahead
    if (modifier.contains("sharp")) angle = 135;
    else if (modifier.contains("slight")) angle = 45;
    else if (modifier.contains("left") || modifier.contains("right")) angle = 90;
    if (left) angle = -angle;
    const double rad = angle * M_PI / 180;
    // a sharp turn folds back next to its own stem: more room between them, a smaller head
    const bool sharp = std::abs(angle) > 90;
    const double shift = sharp ? 28 : angle != 0 ? 16 : 0, length = sharp ? 70 : 44, head = sharp ? 17 : 22;
    const QPointF knee = c + QPointF(left ? shift : -shift, sharp ? -34 : angle == 0 ? 0 : -8);
    const QPointF dir(std::sin(rad), -std::cos(rad)), side(-dir.y(), dir.x());
    const QPointF tip = knee + dir * length;
    p.drawPolyline(QPolygonF({QPointF(knee.x(), c.y() + 44), knee, tip}));
    p.drawPolyline(QPolygonF({tip - dir * head + side * head, tip, tip - dir * head - side * head}));
  }

  bool visible = false;
  QString type, modifier, text, distance, eta;
};
