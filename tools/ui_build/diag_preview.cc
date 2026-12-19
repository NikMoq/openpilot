// Host-only screenshots of the remote diagnostics UI with the actual Qt widgets.
// Build: python3 tools/ui_build/build.py --preview-main tools/ui_build/diag_preview.cc
// Run (cwd selfdrive/ui): PARAMS_ROOT=/tmp/diag-preview-<new> DIAG_ROOT=/tmp/diag-preview-root-<new> \
//   QT_QPA_PLATFORM=offscreen ../../.native-build/pc/diag_preview OUTPUT_DIR
// Fixture data only; no device actions, no network.
#include <QApplication>
#include <QDateTime>
#include <QDir>
#include <QEventLoop>
#include <QFile>
#include <QFileInfo>
#include <QFontDatabase>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QPainter>
#include <QScrollArea>
#include <QScrollBar>
#include <QTimer>
#include <QTranslator>
#include <capnp/message.h>
#include <capnp/serialize.h>
#include <cstdio>
#include <string>
#include <utility>
#include <vector>

#include "common/params.h"
#include "selfdrive/ui/sunnypilot/qt/diag_qr.h"
#include "selfdrive/ui/sunnypilot/qt/offroad/settings/connect_panel.h"
#include "selfdrive/ui/sunnypilot/qt/offroad/settings/settings.h"
#include "selfdrive/ui/sunnypilot/qt/sidebar.h"

static void settle(int ms = 250) {
  QEventLoop loop;
  QTimer::singleShot(ms, &loop, &QEventLoop::quit);
  loop.exec();
}

static void seedParams() {
  Params params;
  for (const auto &pair : std::vector<std::pair<std::string, std::string>>{
      {"LanguageSetting", "main_ru"}, {"IsMetric", "1"}, {"IsOffroad", "1"}, {"IsOnroad", "0"},
      {"OpenpilotEnabledToggle", "1"}, {"ShowAdvancedControls", "1"}, {"SunnylinkEnabled", "0"},
      {"Version", "0.9.8-preview"}, {"GitBranch", "waze"}, {"DongleId", "0123456789abcdef"},
      // What connectd answers (comma Connect drive stats window): 11 drives, 278 km, 5 h.
      {"ApiCache_DriveStats", R"({"all":{"routes":11,"distance":172.5,"minutes":326.0},"week":{"routes":10,"distance":172.43,"minutes":325.7}})"}}) {
    params.put(pair.first, pair.second);
  }
  capnp::MallocMessageBuilder message;
  auto cp = message.initRoot<cereal::CarParams>();
  cp.setBrand("volkswagen");
  cp.setCarFingerprint("VOLKSWAGEN GOLF");
  auto bytes = capnp::messageToFlatArray(message);
  auto data = bytes.asBytes();
  params.put("CarParamsPersistent", reinterpret_cast<const char *>(data.begin()), data.size());
}

static void writeJson(const QString &root, const QString &name, const QJsonObject &object) {
  QDir().mkpath(QFileInfo(root + "/" + name).path());
  QFile file(root + "/" + name);
  file.open(QIODevice::WriteOnly | QIODevice::Truncate);
  file.write(QJsonDocument(object).toJson());
}

static QJsonObject config(bool always_on, bool egress, bool vpn = false) {
  QJsonArray servers;
  if (vpn) {
    servers.append(QJsonObject{{"name", "vps1-vpn"}, {"host", "203.0.113.7"}, {"port", 22},
                               {"transport", QJsonObject{{"protocol", "vpn-subscription"}}}});
  }
  const char *protocols[] = {"vless-reality", "hysteria2", "vless-xhttp", "vless-grpc", "vless-ws", "shadowsocks"};
  for (const char *protocol : protocols) {
    servers.append(QJsonObject{{"name", QString("vps1-%1").arg(protocol)}, {"host", "127.0.0.1"}, {"port", 22},
                               {"transport", QJsonObject{{"protocol", protocol}}}});
  }
  servers.append(QJsonObject{{"name", "vps1-ssh"}, {"host", "203.0.113.7"}, {"port", 22}});
  QJsonObject result{{"schema_version", 1}, {"always_on", always_on}, {"servers", servers}};
  if (egress) {
    result.insert("egress", QJsonObject{{"relay", vpn ? "vps1-vpn" : "vps1-vless-reality"},
                                        {"routes", QJsonObject{{"updates", "bridge"}, {"osm", vpn ? "auto" : "bridge"}}}});
  }
  return result;
}

static void scenario(const QString &root, const QString &kind) {
  QDir(root).removeRecursively();
  QDir().mkpath(root);
  const double now = QDateTime::currentMSecsSinceEpoch() / 1000.0;
  if (kind == "session") {
    writeJson(root, "config.json", config(false, true));
    writeJson(root, "session.json", QJsonObject{{"enabled_until", now + 3 * 3600 + 12 * 60}, {"duration_s", 4 * 3600}});
    writeJson(root, "status.json", QJsonObject{{"state", "connected"}, {"relay", "vps1-vless-reality"}, {"updated_at", now},
      {"egress", QJsonObject{{"bridge", "up"}, {"routes", QJsonObject{{"updates", "bridge"}, {"osm", "bridge"}}}}}});
  } else if (kind == "always") {
    writeJson(root, "config.json", config(true, true));
    writeJson(root, "status.json", QJsonObject{{"state", "waiting"}, {"relay", "vps1-hysteria2"}, {"updated_at", now},
      {"egress", QJsonObject{{"bridge", "down"}, {"routes", QJsonObject{{"updates", "direct"}, {"osm", "bridge"}}}}}});
  } else if (kind == "vpn") {
    writeJson(root, "config.json", config(true, true, true));
    writeJson(root, "status.json", QJsonObject{{"state", "connected"}, {"relay", "vps1-vpn"}, {"updated_at", now},
      {"vpn", QJsonObject{{"servers", 668}, {"kept", 8}, {"country", "NL"}, {"refresh_h", 3}}},
      {"egress", QJsonObject{{"bridge", "up"}, {"routes", QJsonObject{{"updates", "bridge"}, {"osm", "bridge"}}}}}});
  } else if (kind == "nonet") {
    writeJson(root, "config.json", config(true, true, true));
    writeJson(root, "status.json", QJsonObject{{"state", "no_network"}, {"updated_at", now},
      {"vpn", QJsonObject{{"servers", 668}, {"kept", 8}, {"country", ""}, {"refresh_h", 3}}},
      {"egress", QJsonObject{{"bridge", "off"}, {"routes", QJsonObject{}}}}});
  }
  // "none": empty directory -> channel not set up.
}

static bool captureSettings(SettingsWindowSP &window, const QString &root, const QString &kind, const QString &path,
                            bool bottom = true) {
  scenario(root, kind);
  window.setCurrentPanel(0);
  settle(100);
  window.setCurrentPanel(2);  // comma Connect
  settle();
  ConnectPanel *panel = nullptr;
  for (auto *w : window.findChildren<ListWidgetSP *>()) {
    if ((panel = dynamic_cast<ConnectPanel *>(w))) break;
  }
  if (!panel) return false;
  for (auto *scroll : window.findChildren<QScrollArea *>()) {
    if (scroll->isVisible() && scroll->isAncestorOf(panel)) {
      scroll->verticalScrollBar()->setValue(bottom ? scroll->verticalScrollBar()->maximum() : 0);
    }
  }
  settle(2500);  // the panel refreshes itself every 2 s
  return window.grab().save(path);
}

static const char *PREVIEW_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPreviewDeviceKeyOnlyForScreenshots000000 comma-diag-mrone";

// QR setup screen with a fixture qr/state.json (the scanner process is not running here).
static bool captureQr(QWidget &parent, const QString &root, const QJsonObject &state, const QString &path, bool vpn = false) {
  scenario(root, "none");
  diag_qr::ScanDialog dialog(&parent, vpn);  // the constructor clears any previous state.json
  dialog.resize(2160, 1080);
  dialog.show();
  if (!state.isEmpty()) {
    QJsonObject st = state;
    st.insert("updated_at", QDateTime::currentMSecsSinceEpoch() / 1000.0);
    writeJson(root, "qr/state.json", st);
  }
  settle(900);
  const bool ok = dialog.grab().save(path);
  dialog.reject();
  return ok;
}

static bool captureKey(QWidget &parent, const QString &root, const QString &path) {
  scenario(root, "always");
  QDir().mkpath(root + "/private");
  QFile key(root + "/private/id_ed25519.pub");
  key.open(QIODevice::WriteOnly | QIODevice::Truncate);
  key.write(QByteArray(PREVIEW_KEY) + "\n");
  key.close();
  diag_qr::KeyDialog dialog(diag_qr::addDeviceLine(), &parent);
  dialog.resize(2160, 1080);
  dialog.show();
  settle(300);
  return dialog.grab().save(path);
}

static QPixmap captureSidebar(const QString &root, const QString &kind, bool sunnylink, const QString &caption) {
  scenario(root, kind);
  SidebarSP sidebar;
  sidebar.resize(300, 1080);
  sidebar.setProperty("sunnylinkEnabled", sunnylink);
  sidebar.setProperty("recordingAudio", false);  // set by updateState on the device
  sidebar.updateServerStatus(0);
  sidebar.setProperty("tempStatus", QVariant::fromValue(ItemStatus{{QApplication::translate("SidebarSP", "TEMP"), "47°C"}, QColor(255, 255, 255)}));
  sidebar.setProperty("pandaStatus", QVariant::fromValue(ItemStatus{{"PANDA", QApplication::translate("Sidebar", "ONLINE")}, QColor(255, 255, 255)}));
  sidebar.setProperty("connectStatus", QVariant::fromValue(ItemStatus{{"CONNECT", QApplication::translate("Sidebar", "OFFLINE")}, QColor(218, 202, 37)}));
  sidebar.setProperty("sunnylinkStatus", QVariant::fromValue(ItemStatus{{"SUNNYLINK", sunnylink ? QApplication::translate("SidebarSP", "ONLINE") : QApplication::translate("SidebarSP", "DISABLED")},
                                                                       sunnylink ? QColor(255, 255, 255) : QColor(128, 128, 128)}));
  QPixmap shot = sidebar.grab();
  QPixmap framed(340, 1160);
  framed.fill(QColor(20, 20, 20));
  QPainter p(&framed);
  p.drawPixmap(20, 0, shot);
  p.setPen(Qt::white);
  p.setFont(QFont("Inter", 18));
  p.drawText(QRect(0, 1085, 340, 70), Qt::AlignCenter | Qt::TextWordWrap, caption);
  return framed;
}

int main(int argc, char **argv) {
  const QString params_root = QString::fromLocal8Bit(qgetenv("PARAMS_ROOT"));
  const QString diag_root = QString::fromLocal8Bit(qgetenv("DIAG_ROOT"));
  if (!params_root.startsWith("/tmp/diag-preview-") || QFile::exists(params_root) || !diag_root.startsWith("/tmp/diag-preview-root-")) {
    std::fprintf(stderr, "Requires NEW PARAMS_ROOT=/tmp/diag-preview-<x> and DIAG_ROOT=/tmp/diag-preview-root-<x>\n");
    return 2;
  }
  if (argc != 2) {
    std::fprintf(stderr, "Usage: diag_preview OUTPUT_DIR (cwd=selfdrive/ui)\n");
    return 2;
  }
  QDir().mkpath(params_root);
  seedParams();
  QApplication app(argc, argv);
  QTranslator russian;
  if (!russian.load(":/main_ru")) return 3;
  app.installTranslator(&russian);
  for (const QString &name : QDir("../assets/fonts").entryList({"Inter-*.ttf", "JetBrainsMono-Medium.ttf"}, QDir::Files)) {
    QFontDatabase::addApplicationFont("../assets/fonts/" + name);
  }
  app.setStyleSheet("* {font-family: Inter; outline:none;}");
  const QString output = QString::fromLocal8Bit(argv[1]);
  QDir().mkpath(output);

  SettingsWindowSP window;
  window.resize(2160, 1080);
  window.show();
  settle(500);
  bool ok = true;
  ok &= captureSettings(window, diag_root, "session", output + "/00-connect-top-stats.png", false);
  ok &= captureSettings(window, diag_root, "session", output + "/01-connect-session-connected.png");
  ok &= captureSettings(window, diag_root, "always", output + "/02-connect-always-on-searching.png");
  ok &= captureSettings(window, diag_root, "none", output + "/03-connect-not-set-up.png");
  ok &= captureSettings(window, diag_root, "vpn", output + "/09-connect-vpn.png");
  ok &= captureSettings(window, diag_root, "nonet", output + "/10-connect-no-internet.png");

  const QPixmap a = captureSidebar(diag_root, "none", false, "Канал не настроен:\nCONNECT выкл.");
  const QPixmap b = captureSidebar(diag_root, "session", false, "Канал на связи:\nCONNECT = наш сервер");
  const QPixmap c = captureSidebar(diag_root, "vpn", false, "Канал через VPN:\nCONNECT + VPN (страна)");
  const QPixmap d = captureSidebar(diag_root, "nonet", false, "Нет интернета:\nвсё на паузе");
  QPixmap sidebars(a.width() * 4, a.height());
  QPainter painter(&sidebars);
  painter.drawPixmap(0, 0, a);
  painter.drawPixmap(a.width(), 0, b);
  painter.drawPixmap(a.width() * 2, 0, c);
  painter.drawPixmap(a.width() * 3, 0, d);
  painter.end();
  ok &= sidebars.save(output + "/04-sidebar-layouts.png");

  ok &= captureQr(window, diag_root, QJsonObject{{"state", "scanning"}, {"frames", 12}}, output + "/05-qr-scanning.png");
  ok &= captureQr(window, diag_root, QJsonObject{{"state", "found"}, {"token", "0011223344556677"},
    {"summary", QJsonObject{{"name", "vps1"}, {"address", "203.0.113.7"}, {"routes", 10},
      {"transports", QJsonArray{"vless-reality", "hysteria2", "vless-xhttp", "vless-grpc", "vless-ws", "shadowsocks",
                                "vless-xhttp-cdn", "vless-grpc-cdn", "vless-ws-cdn", "ssh"}}}}}, output + "/06-qr-found.png");
  ok &= captureQr(window, diag_root, QJsonObject{{"state", "applied"}, {"routes", 10}, {"device_key", PREVIEW_KEY},
    {"add_device", QString("sudo bash setup_relay.sh add-device \"%1\" 22001").arg(PREVIEW_KEY)}}, output + "/07-qr-applied.png");
  ok &= captureKey(window, diag_root, output + "/08-device-key.png");
  ok &= captureQr(window, diag_root, QJsonObject{{"state", "scanning"}, {"frames", 3}}, output + "/11-qr-vpn-scanning.png", true);
  ok &= captureQr(window, diag_root, QJsonObject{{"state", "found"}, {"token", "0011223344556677"},
    {"summary", QJsonObject{{"name", "VPN"}, {"address", "sub.example.net"}, {"routes", 9},
      {"transports", QJsonArray{"vpn-subscription"}}}}}, output + "/12-qr-vpn-found.png", true);
  std::fprintf(stderr, ok ? "diag preview: OK\n" : "diag preview: FAILED\n");
  return ok ? 0 : 1;
}
