/**
 * Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.
 *
 * This file is part of sunnypilot and is licensed under the MIT License.
 * See the LICENSE.md file in the root directory for more details.
 */

#include "selfdrive/ui/sunnypilot/qt/sidebar.h"

#include "selfdrive/ui/qt/util.h"
#include "selfdrive/ui/sunnypilot/qt/util.h"
#include "selfdrive/ui/sunnypilot/qt/sidebar_temperature.h"
#include "common/params.h"

#include <cmath>

SidebarSP::SidebarSP(QWidget *parent) : Sidebar(parent) {
  // Redirect uiUpdate signal to SidebarSP::updateState instead of Sidebar::updateState
  QObject::disconnect(uiState(), &UIState::uiUpdate, this, &Sidebar::updateState);
  QObject::connect(uiStateSP(), &UIStateSP::uiUpdate, this, &SidebarSP::updateState);
}

void SidebarSP::updateState(const UIStateSP &s) {
  if (!isVisible()) return;
  Sidebar::updateState(s);

  const uint64_t now = nanos_since_boot();
  if (temperature_mode_read_time == 0 || now - temperature_mode_read_time >= 1000000000ULL) {
    bool valid_mode = false;
    const int mode = QString::fromStdString(params.get("SidebarTemperatureMode")).toInt(&valid_mode);
    temperature_mode = valid_mode && mode >= 0 && mode <= 4 ? mode : 0;
    temperature_mode_read_time = now;
  }

  if (temperature_mode != 0) {
    static constexpr const char *device_state = "deviceState";
    const auto &sm = *s.sm;
    const uint64_t received = sm.rcv_time(device_state);
    const bool fresh = received != 0 && now >= received && now - received <= 5000000000ULL;
    float value = std::numeric_limits<float>::quiet_NaN();
    QString label;
    if (temperature_mode == 1) label = tr("CPU");
    if (temperature_mode == 2) label = tr("GPU");
    if (temperature_mode == 3) label = tr("RAM");
    if (temperature_mode == 4) label = tr("MAX");
    if (sm.valid(device_state) && sm.alive(device_state) && fresh) {
      const auto state = sm[device_state].getDeviceState();
      const auto reading = sidebar_temperature::select(temperature_mode, state);
      value = reading.value;
      if (temperature_mode == 4) {
        if (reading.source == sidebar_temperature::Source::CPU) label = tr("CPU");
        if (reading.source == sidebar_temperature::Source::GPU) label = tr("GPU");
        if (reading.source == sidebar_temperature::Source::MEMORY) label = tr("RAM");
      }
    }
    const QString reading = sidebar_temperature::usable(value)
      ? QString::number(std::lround(value)) + QString::fromUtf8("°C")
      : QString::fromUtf8("—");
    // Sidebar::updateState already selected the thermal-status colour.
    setProperty("tempStatus", QVariant::fromValue(ItemStatus{{label, reading}, temp_status.second}));
  }

  ItemStatus sunnylinkStatus;
  auto sl_dongle_id = getSunnylinkDongleId();
  auto last_sunnylink_ping_str = params.get("LastSunnylinkPingTime");
  auto last_sunnylink_ping = std::stoull(last_sunnylink_ping_str.empty() ? "0" : last_sunnylink_ping_str);
  auto elapsed_sunnylink_ping = nanos_since_boot() - last_sunnylink_ping;
  sunnylink_enabled = params.getBool("SunnylinkEnabled");
  updateServerStatus(now);

  QString status = tr("DISABLED");
  QColor color = disabled_color;

  if (sunnylink_enabled && last_sunnylink_ping == 0) {
    // If sunnylink is enabled, but we don't have a dongle id, and we haven't received a ping yet, we are registering
    status = sl_dongle_id.has_value() ? tr("OFFLINE") : tr("REGIST...");
    color = sl_dongle_id.has_value() ? warning_color : progress_color;
  } else if (sunnylink_enabled) {
    // If sunnylink is enabled, we are considered online if we have received a ping in the last 80 seconds, else error.
    status = elapsed_sunnylink_ping < 80000000000ULL ? tr("ONLINE") : tr("ERROR");
    color = elapsed_sunnylink_ping < 80000000000ULL ? good_color : danger_color;
  }
  sunnylinkStatus = ItemStatus{{tr("SUNNYLINK"), status}, color};
  setProperty("sunnylinkStatus", QVariant::fromValue(sunnylinkStatus));
}

void SidebarSP::updateServerStatus(uint64_t now) {
  // Remote diagnostics channel (sunnypilot/diag): file reads at most every 2 s.
  if (now != 0 && diag_read_time != 0 && now - diag_read_time < 2000000000ULL) return;
  diag_read_time = now;
  const diag_channel::Status s = diag_channel::read();
  diag_configured = s.configured;
  QString value = tr("OFF");
  QColor color = disabled_color;
  if (s.state == "connected") {
    value = tr("ONLINE");
    color = good_color;
  } else if (s.state == "connecting" || s.state == "waiting") {
    value = tr("SEARCH");
    color = warning_color;
  } else if (s.state == "config_error" || s.state == "no_device_key") {
    value = tr("ERROR");
    color = danger_color;
  } else if (s.state == "no_network") {
    value = tr("NO NETWORK");
    color = disabled_color;
  }
  setProperty("serverStatus", QVariant::fromValue(ItemStatus{{tr("SERVER"), value}, color}));

  vpn_configured = s.configured && s.vpn;
  QString vpn_value = tr("SEARCH");
  QColor vpn_color = warning_color;
  if (s.via_vpn) {
    vpn_value = s.vpn_country.isEmpty() ? tr("ONLINE") : tr("ONLINE") + " " + s.vpn_country;
    vpn_color = good_color;
  } else if (s.state == "no_network") {
    vpn_value = tr("NO NETWORK");
    vpn_color = disabled_color;
  } else if (s.vpn_kept > 0) {
    vpn_value = tr("READY");
    vpn_color = progress_color;
  } else if (!s.vpn_error.isEmpty() && s.vpn_error != "no_subscription") {
    vpn_value = tr("ERROR");
    vpn_color = danger_color;
  } else if (!s.running) {
    vpn_value = tr("OFF");
    vpn_color = disabled_color;
  }
  setProperty("vpnStatus", QVariant::fromValue(ItemStatus{{tr("VPN"), vpn_value}, vpn_color}));
}

void SidebarSP::drawMetricSized(QPainter &p, const QPair<QString, QString> &label, QColor c, int y, int height, int font_size) {
  // Same look as Sidebar::drawMetric, with a configurable height for five metrics.
  const QRect rect = {30, y, 240, height};
  p.setPen(Qt::NoPen);
  p.setBrush(QBrush(c));
  p.setClipRect(rect.x() + 4, rect.y(), 18, rect.height(), Qt::ClipOperation::ReplaceClip);
  p.drawRoundedRect(QRect(rect.x() + 4, rect.y() + 4, 100, height - 8), 18, 18);
  p.setClipping(false);
  QPen pen = QPen(QColor(0xff, 0xff, 0xff, 0x55));
  pen.setWidth(2);
  p.setPen(pen);
  p.setBrush(Qt::NoBrush);
  p.drawRoundedRect(rect, 20, 20);
  p.setPen(QColor(0xff, 0xff, 0xff));
  p.setFont(InterFont(font_size, QFont::DemiBold));
  p.drawText(rect.adjusted(22, 0, 0, 0), Qt::AlignCenter, label.first + "\n" + label.second);
}

void SidebarSP::drawSidebar(QPainter &p) {
  Sidebar::drawSidebar(p);
  // metrics
  if (!diag_configured) {
    // Remote channel not set up: unchanged layout.
    drawMetric(p, temp_status.first, temp_status.second, 310);
    drawMetric(p, panda_status.first, panda_status.second, 440);
    drawMetric(p, connect_status.first, connect_status.second, 570);
    drawMetric(p, sunnylink_status.first, sunnylink_status.second, 700);
    return;
  }
  // Server (and VPN) right below temperature; sunnylink only when it is on (unofficial devices keep it off).
  QList<ItemStatus> metrics{temp_status, server_status};
  if (vpn_configured) metrics << vpn_status;
  metrics << panda_status << connect_status;
  if (sunnylink_enabled) metrics << sunnylink_status;
  if (metrics.size() <= 4) {
    for (int i = 0; i < metrics.size(); i++) drawMetric(p, metrics[i].first, metrics[i].second, 310 + 130 * i);
  } else {
    // Compact metrics above the home button (y 860).
    const int n = metrics.size(), top = 300, step = 545 / n, height = step - 5, font = n > 5 ? 27 : 30;
    for (int i = 0; i < n; i++) drawMetricSized(p, metrics[i].first, metrics[i].second, top + i * step, height, font);
  }
}
