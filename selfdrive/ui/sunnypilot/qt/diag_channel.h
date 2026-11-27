/**
 * Remote diagnostics channel (sunnypilot/diag) state for the Qt UI.
 *
 * Header-only on purpose: the shipped UI compile list comes from
 * compile_commands.json. Reads the same files as diagd/diagctl
 * (status.json, session.json, config.json under the diag root) and writes the
 * session file in the same format, so UI, CLI and daemon never diverge.
 */
#pragma once

#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QSaveFile>
#include <QString>

namespace diag_channel {

inline QString root() {
  const QByteArray override_root = qgetenv("DIAG_ROOT");
  if (!override_root.isEmpty()) return QString::fromLocal8Bit(override_root);
  if (QFile::exists("/TICI")) return "/data/diag";
  return QDir::homePath() + "/.comma/diag";
}

inline QJsonObject readJson(const QString &name, qint64 max_bytes = 64 * 1024) {
  QFile file(root() + "/" + name);
  if (file.size() > max_bytes || !file.open(QIODevice::ReadOnly)) return {};
  return QJsonDocument::fromJson(file.readAll()).object();
}

struct Status {
  bool configured = false;   // config.json present (channel set up on this device)
  bool running = false;      // diagd wrote status recently
  bool always_on = false;
  QString state;             // connected / connecting / waiting / idle / config_error / no_device_key / stopped
  QString relay;
  QString transport;         // vless-reality, hysteria2, ... or ssh
  QString bridge;            // up / down / off / "" (no egress)
  QString route_updates;     // direct / bridge
  QString route_osm;
  int relays = 0;
  int remaining_s = 0;       // time-limited session
};

inline int sessionRemaining() {
  const QJsonObject session = readJson("session.json", 4096);
  if (!session.contains("enabled_until")) return 0;
  const double remaining = session.value("enabled_until").toDouble() - QDateTime::currentMSecsSinceEpoch() / 1000.0;
  return remaining > 0 && remaining <= 24 * 3600 ? int(remaining) : 0;
}

inline Status read() {
  Status s;
  const QJsonObject config = readJson("config.json");
  s.configured = !config.isEmpty();
  s.always_on = config.value("always_on").toBool();
  const QJsonArray servers = config.value("servers").toArray();
  s.relays = servers.size();
  const QJsonObject status = readJson("status.json", 16 * 1024);
  const double updated = status.value("updated_at").toDouble();
  s.running = updated > 0 && QDateTime::currentMSecsSinceEpoch() / 1000.0 - updated < 60 &&
              status.value("state").toString() != "stopped";
  s.state = s.running ? status.value("state").toString() : QString();
  s.relay = status.value("relay").toString();
  for (const auto &item : servers) {
    const QJsonObject server = item.toObject();
    if (server.value("name").toString() == s.relay) {
      s.transport = server.contains("transport") ? server.value("transport").toObject().value("protocol").toString() : "ssh";
    }
  }
  const QJsonObject egress = status.value("egress").toObject();
  s.bridge = s.running ? egress.value("bridge").toString() : QString();
  s.route_updates = egress.value("routes").toObject().value("updates").toString();
  s.route_osm = egress.value("routes").toObject().value("osm").toString();
  s.remaining_s = sessionRemaining();
  return s;
}

inline void audit(const QString &event, const QJsonObject &fields = {}) {
  QJsonObject record = fields;
  record.insert("t", QDateTime::currentMSecsSinceEpoch() / 1000.0);
  record.insert("event", event);
  record.insert("source", "ui");
  QFile file(root() + "/audit.jsonl");
  if (file.open(QIODevice::WriteOnly | QIODevice::Append)) {
    file.setPermissions(QFileDevice::ReadOwner | QFileDevice::WriteOwner);
    file.write(QJsonDocument(record).toJson(QJsonDocument::Compact) + "\n");
  }
}

// Same format as sunnypilot/diag/session.py enable(); durations 1/4/24 h only.
inline bool enableSession(int duration_s) {
  if (duration_s != 3600 && duration_s != 4 * 3600 && duration_s != 24 * 3600) return false;
  if (!QDir().mkpath(root())) return false;
  QFile::setPermissions(root(), QFileDevice::ReadOwner | QFileDevice::WriteOwner | QFileDevice::ExeOwner);
  QSaveFile file(root() + "/session.json");
  if (!file.open(QIODevice::WriteOnly)) return false;
  const double until = QDateTime::currentMSecsSinceEpoch() / 1000.0 + duration_s;
  file.write(QJsonDocument(QJsonObject{{"enabled_until", until}, {"duration_s", duration_s}, {"source", "ui"}}).toJson(QJsonDocument::Compact));
  file.setPermissions(QFileDevice::ReadOwner | QFileDevice::WriteOwner);
  if (!file.commit()) return false;
  audit("enable", {{"duration_s", duration_s}});
  return true;
}

inline void disableSession() {
  QFile::remove(root() + "/session.json");
  audit("disable");
}

}  // namespace diag_channel
