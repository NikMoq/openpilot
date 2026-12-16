/**
 * Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.
 *
 * This file is part of sunnypilot and is licensed under the MIT License.
 * See the LICENSE.md file in the root directory for more details.
 */

#pragma once

#include <cstdint>
#include <memory>

#include "selfdrive/ui/qt/sidebar.h"

#include "selfdrive/ui/sunnypilot/qt/diag_channel.h"
#include "selfdrive/ui/sunnypilot/ui.h"

class SidebarSP : public Sidebar {
  Q_OBJECT
  Q_PROPERTY(ItemStatus sunnylinkStatus MEMBER sunnylink_status NOTIFY valueChanged);
  Q_PROPERTY(ItemStatus serverStatus MEMBER server_status NOTIFY valueChanged);
  Q_PROPERTY(ItemStatus vpnStatus MEMBER vpn_status NOTIFY valueChanged);
  Q_PROPERTY(bool sunnylinkEnabled MEMBER sunnylink_enabled NOTIFY valueChanged);
  Q_PROPERTY(QString sidebarTemp MEMBER sidebar_temp_str NOTIFY valueChanged);

public slots:
  void updateState(const UIStateSP &s);

public:
  explicit SidebarSP(QWidget *parent = 0);
  // Re-reads the diag channel files at most every 2 s (now = nanos_since_boot); 0 forces a read.
  void updateServerStatus(uint64_t now);

private:
  void drawSidebar(QPainter &p) override;
  void drawMetricSized(QPainter &p, const QPair<QString, QString> &label, QColor c, int y, int height, int font_size);

  Params params;
  QString sidebar_temp_str = "0";
  int temperature_mode = 0;
  uint64_t temperature_mode_read_time = 0;
  uint64_t diag_read_time = 0;
  bool diag_configured = false;
  bool vpn_configured = false;
  bool sunnylink_enabled = false;

protected:
  const QColor progress_color = QColor(3, 132, 252);
  const QColor disabled_color = QColor(128, 128, 128);

  ItemStatus sunnylink_status;
  ItemStatus server_status;
  ItemStatus vpn_status;
};
