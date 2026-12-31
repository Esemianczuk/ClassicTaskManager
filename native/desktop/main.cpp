#include "manager.h"
#include <QLocalServer>
#include <QLocalSocket>

using namespace ctm;

int main(int argc, char** argv) {
    QGuiApplication::setHighDpiScaleFactorRoundingPolicy(
        Qt::HighDpiScaleFactorRoundingPolicy::PassThrough);
    QApplication app(argc, argv);
    app.setOrganizationName("ClassicTaskManager");
    app.setApplicationName("TaskManagerQt6");
    app.setApplicationDisplayName("Task Manager");
    app.setDesktopFileName("classic-task-manager-qt6");
    app.setApplicationVersion(QString::fromUtf8(ctm_version()));
    QCommandLineParser parser;
    parser.addHelpOption();
    parser.addVersionOption();
    parser.addOption(
        {"isolated",
         "Use temporary preferences and disable single instance and tray integration."});
    parser.addOption({"tab", "Open a tab by name, or its number from 1 to 8.", "name"});
    parser.addOption({"merge", "Combine Performance and GPU (side-by-side or stacked).", "layout"});
    parser.addOption({"logical", "Show a graph for each logical CPU."});
    parser.process(app);
    QStringList tabs = {"applications", "processes",  "services", "performance",
                        "gpu",          "networking", "users",    "drives"};
    auto page = parser.value("tab").toLower();
    bool adapters = page == "adapters";
    if (adapters || page == "network")
        page = "networking";
    if (page == "cpu")
        page = "performance";
    const auto layout = parser.value("merge");
    if (parser.isSet("merge")) {
        if (layout != "side-by-side" && layout != "stacked")
            parser.showHelp(2);
        if (page.isEmpty())
            page = "performance";
    }
    int index = tabs.indexOf(page);
    if (index < 0 && !page.isEmpty())
        index = page.toInt() - 1;
    if (!page.isEmpty() && (index < 0 || index >= 8))
        parser.showHelp(2);
    QLocalServer server;
    std::unique_ptr<QTemporaryDir> profile;
    if (parser.isSet("isolated")) {
        profile = std::make_unique<QTemporaryDir>();
        if (!profile->isValid())
            return 1;
        QSettings::setDefaultFormat(QSettings::IniFormat);
        QSettings::setPath(QSettings::IniFormat, QSettings::UserScope, profile->path());
        app.setProperty("isolated", true);
    } else {
        QByteArray key = (QDir::homePath() + qEnvironmentVariable("DISPLAY") +
                          qEnvironmentVariable("WAYLAND_DISPLAY"))
                             .toUtf8();
        const S name =
            "ClassicTaskManagerQt6-" +
            QString::fromLatin1(
                QCryptographicHash::hash(key, QCryptographicHash::Sha256).toHex().left(24));
        server.setSocketOptions(QLocalServer::UserAccessOption);
        if (!server.listen(name)) {
            QLocalSocket client;
            client.connectToServer(name);
            if (client.waitForConnected(1200)) {
                client.disconnectFromServer();
                return 0;
            }
            if (client.error() != QLocalSocket::ConnectionRefusedError ||
                !QLocalServer::removeServer(name) || !server.listen(name))
                return 1;
        }
    }
    initStyle();
    Manager manager;
    QObject::connect(&server, &QLocalServer::newConnection, &manager, [&] {
        while (auto* socket = server.nextPendingConnection())
            socket->deleteLater();
        manager.restore();
    });
    if (!layout.isEmpty())
        manager.combined->setMode(layout == "stacked" ? Layout::Rows : Layout::Columns);
    if (index >= 0)
        manager.selectPage(index);
    if (adapters)
        manager.net->tabs->setCurrentIndex(1);
    if (parser.isSet("logical"))
        manager.toggle(true, manager.prefs.value("kernelTimes", false).toBool());
    manager.show();
    return app.exec();
}
