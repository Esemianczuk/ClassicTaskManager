// Interaction checks against the linked Rust engine. All test actions are
// scoped to child processes started by this executable. No elevated requests.
#include "manager.h"
#include <QtTest/QTest>
#include <QtTest/QSignalSpy>
#include <iostream>

using namespace ctm;
static void ensure(bool value, const char* reason) {
    if (!value)
        throw std::runtime_error(reason);
}
static void waitFor(std::function<bool()> check, const char* reason) {
    QElapsedTimer timer;
    timer.start();
    while (!check() && timer.elapsed() < 6000)
        QTest::qWait(20);
    ensure(check(), reason);
}
template <class T> static T* child(QWidget* parent, S name) {
    for (auto* w : parent->findChildren<QWidget*>())
        if (auto* t = dynamic_cast<T*>(w); t && t->objectName() == name)
            return t;
    return nullptr;
}
static QAction* action(QWidget& parent, S substring) {
    for (auto* a : parent.findChildren<QAction*>())
        if (a->text().contains(substring))
            return a;
    return nullptr;
}
static Panel* opening(Manager& w) {
    for (auto* c : w.findChildren<QWidget*>())
        if (auto* p = dynamic_cast<Panel*>(c); p && p->isVisible())
            return p;
    return nullptr;
}
static void checkPage(Manager& w, int page) {
    auto* bar = w.tabs->tabBar();
    QTest::mouseClick(bar, Qt::LeftButton, Qt::NoModifier, bar->tabRect(page).center());
    QTest::qWait(10);
    ensure(w.tabs->currentIndex() == page, "Unable to switch pages");
    auto shot = w.grab();
    ensure(!shot.isNull(), "Empty window grab");
    ensure(std::abs(shot.width() - w.width() * w.devicePixelRatioF()) <= 1,
           "Unexpected device-pixel width");
    ensure(std::abs(shot.height() - w.height() * w.devicePixelRatioF()) <= 1,
           "Unexpected device-pixel height");
    ensure(w.title->height() == 20, "Classic title strip has changed size");
}
static void verifyPausedRefresh(Manager& w) {
    ensure(w.paused(), "Manual refresh test requires paused sampling");
    auto* refresh = action(w, "Refresh Now");
    auto* watcher = w.findChild<QFutureWatcherBase*>("System sample");
    ensure(watcher && refresh && refresh->shortcut() == QKeySequence(Qt::Key_F5),
           "Missing F5 refresh");
    QSignalSpy completions(watcher, &QFutureWatcherBase::finished);
    auto phase = w.perf->all->phase;
    // Trigger a manual refresh during an existing poll. Multiple requests
    // should coalesce into one follow-up while the table stays under a menu.
    w.poll();
    refresh->trigger();
    refresh->trigger();
    QMenu menu(&w);
    menu.addAction("Hold selection");
    menu.popup(w.mapToGlobal(w.rect().center()));
    waitFor([&] { return completions.count() >= 2; }, "Queued manual sample was lost");
    ensure(QApplication::activePopupWidget() == &menu && w.perf->all->phase == phase,
           "Refresh moved rows under an active menu");
    menu.close();
    waitFor([&] { return w.perf->all->phase > phase; }, "Paused view dropped the deferred sample");
    QTest::qWait(100);
    ensure(w.paused() && completions.count() == 2 && w.perf->all->phase == phase + 1,
           "Manual refresh restarted polling or displayed a stale sample");
}
static void verifyMerge(Manager& w) {
    ensure(w.tabs->indexOf(w.perf) == 3 && w.tabs->indexOf(w.gpu) == 4 &&
               w.tabs->indexOf(w.net) == 5,
           "Tab order");
    auto original = w.snapshot;
    auto s = original;
    const qint64 pid = qApp->applicationPid();
    s["gpu_error"] = "";
    s["gpus"] =
        Array{Row{{"index", 0},
                  {"name", "Test adapter"},
                  {"temp", 77},
                  {"gpu", 28},
                  {"total", 8192},
                  {"used", 2048},
                  {"encoder", 4},
                  {"decoder", 0},
                  {"processes", Row{{S::number(pid), Row{{"used", 2048}}}}}},
              Row{{"index", 1}, {"name", "Shared adapter"}, {"shared_memory", true}, {"gpu", 11}}};
    s["temperatures"] =
        Array{Row{{"id", "nvml:0"}, {"kind", "gpu"}, {"celsius", 77}, {"name", "GPU 0"}},
              Row{{"id", "cpu"}, {"kind", "cpu"}, {"celsius", 58}, {"name", "CPU"}}};
    w.apply(s);
    w.toggle(true, true);
    checkPage(w, 4);
    auto* plus = child<QToolButton>(&w, "Combine");
    auto* arrow = child<QToolButton>(&w, "Layout");
    ensure(plus && arrow && plus->isVisible() && plus->text() == "+", "Missing join control");
    const auto phase = w.perf->all->phase;
    auto choose = [&](QToolButton* button, S name) {
        QTest::mouseClick(button, Qt::LeftButton);
        QTest::qWait(15);
        auto* menu = QApplication::activePopupWidget();
        ensure(menu && menu->objectName() == "History layout", "History picker failed to open");
        auto* tile = child<QToolButton>(menu, name);
        ensure(tile && tile->isVisible(), "Missing layout preview");
        QTest::mouseClick(tile, Qt::LeftButton);
        QTest::qWait(25);
    };
    choose(plus, "Side by side");
    auto* split = child<QSplitter>(&w, "History panes");
    ensure(w.tabs->currentWidget() == w.perf && !w.tabs->isTabVisible(4) && split &&
               split->orientation() == Qt::Horizontal && split->count() == 2 &&
               split->widget(0) == w.perf->charts && split->widget(1) == w.gpu->charts &&
               w.gpu->charts->isVisible() && w.perf->charts->isVisible(),
           "Side by side did not join live graphs");
    auto countText = [&](S reading) {
        int count = 0;
        for (auto* l : w.perf->findChildren<QLabel*>())
            if (l->isVisible() && l->text().contains(reading))
                count++;
        return count;
    };
    ensure(countText("77 °C") == 1 && countText("58 °C") == 1,
           "Combined temperatures missing or duplicated");
    ensure(w.perf->sensors.contains("nvml:0"), "GPU history discarded");
    auto* selector = w.gpu->header->findChild<QComboBox*>();
    ensure(selector, "Missing device picker");
    selector->setCurrentIndex(1);
    ensure(w.gpu->table->isHidden() && countText("77 °C") == 1,
           "Missing alternate sensor or stale GPU clients");
    selector->setCurrentIndex(0);
    auto* handle = split->handle(1);
    auto oldSizes = split->sizes();
    QTest::mousePress(handle, Qt::LeftButton);
    QTest::mouseMove(handle, handle->rect().center() + QPoint(45, 0));
    QTest::mouseRelease(handle, Qt::LeftButton);
    ensure(split->sizes() != oldSizes && w.prefs.contains("split/columns"),
           "Divider cannot resize panes");
    const int moved = split->sizes()[0];
    choose(arrow, "Stacked");
    ensure(split->orientation() == Qt::Vertical && w.prefs.value("combined") == "stacked",
           "Stacking failed");
    checkPage(w, 1);
    auto self = w.index.value(pid);
    self["engine"] = "GPU 0";
    selector->setCurrentIndex(1);
    QTimer::singleShot(20, &w, [] {
        auto* menu = qobject_cast<QMenu*>(QApplication::activePopupWidget());
        if (!menu)
            return;
        if (auto* go = action(*menu, "Go To &GPU"))
            go->trigger();
        menu->close();
    });
    w.processMenu(self, w.mapToGlobal(w.rect().center()));
    ensure(selector->currentIndex() == 0 && w.gpu->table->item()["pid"].toInteger() == pid,
           "Go To GPU did not focus the matching client");
    QTest::qWait(20);
    ensure(w.current() == w.gpu->table && w.gpu->table->isVisible() &&
               action(w, "CPU &History")->isVisible(),
           "GPU process commands or CPU history menu lost");
    auto* system = child<QPushButton>(&w, "System details");
    QTest::mouseClick(system, Qt::LeftButton);
    ensure(w.perf->details->isVisible() && !w.gpu->table->isVisible(),
           "System details toggle failed");
    QTest::mouseClick(system, Qt::LeftButton);
    w.compact();
    ensure(w.gpu->charts->isVisible() && w.perf->charts->isVisible() && !w.gpu->header->isVisible(),
           "Combined compact mode");
    w.compact();
    choose(arrow, "Side by side");
    ensure(std::abs(split->sizes()[0] - moved) <= 2, "Lost column split");
    ensure(w.perf->all->phase == phase, "Layout change sampled while paused");
    checkPage(w, 5);
    ensure(w.current() == w.net->apps, "Networking index changed while merged");
    w.selectPage(4);
    ensure(w.tabs->currentWidget() == w.perf, "GPU navigation targeted a hidden tab");
    QTest::mouseClick(plus, Qt::LeftButton);
    QTest::qWait(20);
    ensure(w.tabs->currentWidget() == w.gpu && w.tabs->isTabVisible(4) &&
               w.gpu->table->isVisible() && w.gpu->isAncestorOf(w.gpu->charts) &&
               w.perf->isAncestorOf(w.perf->charts) && w.prefs.value("combined") == "separate" &&
               plus->text() == "+",
           "Separate did not restore GPU");
    checkPage(w, 3);
    ensure(countText("77 °C") == 1 && w.perf->details->isVisible(),
           "Standalone performance not restored");
    choose(plus, "Stacked");
    s["gpus"] = Array{};
    s["temperatures"] = Array{};
    w.apply(s);
    ensure(!w.gpu->charts->isVisible() && w.gpu->error->isVisible() &&
               !w.perf->thermal->isVisible() && w.perf->charts->isVisible(),
           "Stale combined sensors or GPU");
    w.combined->setMode(Layout::Separate);
    w.apply(original);
    w.toggle(false, false);
    QTest::mouseClick(plus, Qt::LeftButton);
    QTest::qWait(20);
    auto* picker = QApplication::activePopupWidget();
    ensure(picker, "Missing picker");
    QTest::keyClick(picker, Qt::Key_Escape);
    ensure(!w.combined->merged() && !QApplication::activePopupWidget(), "Cancel changed layout");
    auto keyChoice = [&](QToolButton* button, Qt::Key direction, S name, Layout expected) {
        QTest::mouseClick(button, Qt::LeftButton);
        QTest::qWait(20);
        auto* menu = QApplication::activePopupWidget();
        auto* start = QApplication::focusWidget();
        ensure(menu && start && menu->isAncestorOf(start), "Picker has no keyboard focus");
        QTest::keyClick(start, direction);
        auto* tile = QApplication::focusWidget();
        ensure(tile && tile->objectName() == name, "Arrow key left the preview tiles");
        QTest::keyClick(tile, Qt::Key_Return);
        QTest::qWait(15);
        ensure(w.combined->mode == expected && !QApplication::activePopupWidget(),
               "Enter selected the wrong layout");
    };
    keyChoice(plus, Qt::Key_Right, "Stacked", Layout::Rows);
    keyChoice(arrow, Qt::Key_Left, "Side by side", Layout::Columns);
    w.combined->setMode(Layout::Separate);
}
static void verifyViews(Manager& w) {
    ensure(w.tabs->count() == 8, "Expected eight classic tabs");
    for (int i = 0; i < 8; i++)
        checkPage(w, i);
    checkPage(w, 3);
    auto* chart = w.perf->all;
    ensure(chart->isVisible(), "Missing combined CPU graph");
    QContextMenuEvent menu(QContextMenuEvent::Mouse, chart->rect().center(),
                           chart->mapToGlobal(chart->rect().center()));
    QApplication::sendEvent(chart, &menu);
    auto* popup = qobject_cast<QMenu*>(QApplication::activePopupWidget());
    ensure(popup, "CPU menu failed to open");
    auto* logical = popup->actions().value(1);
    ensure(logical && logical->text().contains("Logical CPUs"), "Missing logical CPU option");
    logical->trigger();
    popup->close();
    QTest::qWait(30);
    auto cpus = w.snapshot["cpu_ids"].toArray().size();
    int visible = 0;
    for (auto* obj : w.perf->cpuBox->findChildren<QWidget*>())
        if (dynamic_cast<Graph*>(obj) && obj->isVisible())
            visible++;
    ensure(cpus > 0 && visible == cpus, "Logical CPU chart count incorrect");
    w.toggle(false, true);
    ensure(chart->channels == 2 && chart->isVisible(), "Kernel time overlay");
    QTest::mouseDClick(chart, Qt::LeftButton);
    ensure(!w.title->isVisible(), "Compact view did not open");
    QTest::keyClick(chart, Qt::Key_Escape);
    ensure(w.title->isVisible(), "Compact view did not restore");
    checkPage(w, 5);
    ensure(w.net->tabs->tabText(0) == "Applications" && w.net->tabs->tabText(1) == "Adapters",
           "Incorrect network subtab order");
    w.net->local->toggle();
    w.net->local->toggle();
    w.net->tabs->setCurrentIndex(1);
    ensure(w.current() == w.net->adapters, "Wrong adapter table");
    w.net->tabs->setCurrentIndex(0);
    checkPage(w, 1);
    auto* t = w.proc;
    auto pid = qApp->applicationPid();
    auto self = w.index.value(pid);
    ensure(!self.isEmpty() && !actionable(self), "Missing self-protection");
    ensure(!actionable({{"pid", 2000}, {"start", 1}, {"protected", true}}),
           "Protected process should be read-only");
    ensure(t->pick("pid", pid), "Can't select self");
    int col = 1;
    auto* header = t->horizontalHeader();
    QTest::mouseClick(header->viewport(), Qt::LeftButton, Qt::NoModifier,
                      {header->sectionViewportPosition(col) + 10, 9});
    ensure(header->sortIndicatorSection() == col && t->item()["pid"].toInteger() == pid,
           "Sort lost identity");
    Row replacement = self;
    replacement["start"] = self["start"].toInteger() + 1;
    t->fill({replacement});
    ensure(t->item().isEmpty(), "Reused PID inherited selection");
    ensure(w.process(replacement).isEmpty(), "Unsafe reused PID lookup");
    w.go(self);

    for (auto* f : w.tabs->currentWidget()->findChildren<QLineEdit*>())
        if (f->placeholderText().contains("Find process")) {
            f->setText("pid:" + S::number(pid));
            ensure(t->modelData->rowCount() == 1, "PID filter");
            f->clear();
        }
    w.tree(self);
    auto* family = opening(w);
    ensure(family && family->findChild<QTreeWidget*>()->topLevelItemCount(), "No process subtree");
    family->close();
    QTest::qWait(10);
    w.properties(self);
    auto* prop = opening(w);
    ensure(prop, "Process details did not open");
    auto* tabs = prop->findChild<QTabWidget*>();
    ensure(tabs && tabs->count() == 4, "Process detail pages");
    for (int i = 0; i < 4; i++) {
        if (!tabs->isTabVisible(i))
            continue;
        tabs->setCurrentIndex(i);
        waitFor([&] { return !prop->pending; }, "Property request timed out");
    }
#ifdef Q_OS_LINUX
    auto* files = child<Table>(prop, "Open Files");
    ensure(files && files->modelData->rowCount(), "Open files not loaded");
    tabs->setCurrentIndex(1);
    tabs->setCurrentIndex(2);
    waitFor([&] { return !prop->pending; }, "Rapid property page change stalled");
    ensure(child<Table>(prop, "Threads")->modelData->rowCount(),
           "Stale section replaced thread details");
#elif defined(Q_OS_MACOS)
    ensure(!tabs->isTabVisible(2), "Unsupported thread view visible");
#elif defined(Q_OS_WIN)
    ensure(!tabs->isTabVisible(3), "Unsupported files view visible");
#endif
    prop->close();
    QTest::qWait(10);
    w.resources();
    auto* resources = opening(w);
    ensure(resources, "Resource monitor did not open");
    waitFor([&] { return !resources->pending; }, "Volume request timed out");
    w.resources(true);
    ensure(resources->findChild<QTabWidget*>()->currentIndex() == 1,
           "Unable to switch to connections");
    waitFor([&] { return !resources->pending; }, "Endpoint request timed out");
    resources->close();
    QTest::qWait(10);
    auto s = w.snapshot;
    s["temperatures"] = Array{Row{{"id", "cpu"},
                                  {"name", "Test channel"},
                                  {"kind", "cpu"},
                                  {"source", "fixture"},
                                  {"celsius", 45.0}}};
    w.apply(s);
    checkPage(w, 3);
    w.temperatures();
    auto* panel = opening(w);
    ensure(panel, "Missing temperature dialog");
    auto* readings = child<Table>(panel, "Temperatures");
    ensure(readings && readings->item()["celsius"] == 45, "Temperature value");
    s["temperatures"] = Array{Row{{"id", "cpu"},
                                  {"name", "Test channel"},
                                  {"kind", "cpu"},
                                  {"source", "fixture"},
                                  {"celsius", 81.0}}};
    w.apply(s);
    ensure(readings->item()["low"] == 45 && readings->item()["high"] == 81, "Temperature extrema");
    ensure(readings->model()->index(0, 1).data(Qt::ForegroundRole).value<QColor>() == heat(81),
           "Temperature color");
    s["temperatures"] = Array{};
    w.apply(s);
    ensure(!opening(w) && !w.perf->thermal->isVisible(), "Stale temperature remained visible");
    ensure(heat(59.99) != heat(60) && heat(79.99) != heat(80), "Incorrect temperature boundaries");
    // Simulate a shared-memory GPU and a disk without active-time counters
    // on every platform, even when the host has a discrete adapter.
    s["gpus"] = Array{Row{{"index", 0},
                          {"name", "Shared GPU"},
                          {"shared_memory", true},
                          {"used", 134217728},
                          {"gpu", 27},
                          {"processes", Row{}}}};
    s["disks"] = Array{
        Row{{"name", "disk0"}, {"model", "Storage"}, {"read_rate", 4096}, {"write_rate", 8192}}};
    s["cpu"] = Array{Array{50, Val::Null}, Array{50, Val::Null}};
    w.apply(s);
    checkPage(w, 3);
    ensure(!action(w, "Kernel Times")->isVisible() && !w.perf->all->toolTip().contains("Kernel"),
           "Missing CPU kernel times exposed");
    checkPage(w, 4);
    QStringList titles;
    for (auto* box : w.gpu->findChildren<QGroupBox*>())
        if (box->isVisible())
            titles << box->title();
    ensure(!w.gpu->table->isVisible() && titles.join(" ").contains("Unified Memory   128 MB") &&
               !titles.join(" ").contains("Video"),
           "Shared-memory GPU must show raw measured bytes only");
    checkPage(w, 7);
    for (auto* box : w.drives->findChildren<QGroupBox*>())
        ensure(!box->isVisible() || !box->title().contains("Active Time"),
               "Unavailable disk busy time displayed");
    ensure(w.drives->table->item()["read_rate"] == 4096, "Disk throughput lost");
    s["gpus"] = Array{};
    s["disks"] = Array{};
    s["net"] = Array{};
    s["net_apps"] = Array{};
    s["net_external"] = Array{};
    w.apply(s);
    ensure(!w.drives->table->modelData->rowCount() && !w.gpu->table->modelData->rowCount(),
           "Removed device data is stale");
}
#ifdef Q_OS_LINUX
// Confirm dialogs are exercised against a dedicated, unprivileged child only.
// The only operation ever accepted is ending that exact child by PID/start.
static void verifyControls(Manager& w) {
    QProcess child;
    child.start(QCoreApplication::applicationFilePath(), {"--test-child"});
    ensure(child.waitForStarted(), "Could not launch disposable test process");
    qint64 pid = child.processId();
    w.poll();
    waitFor([&] { return w.index.contains(pid); }, "Child missing from live samples");
    auto row = w.index.value(pid);
    ensure(actionable(row), "Child should be actionable");
    w.go(row);
    bool affinityShown = false, defaultCancel = false, treeShown = false;
    QTimer::singleShot(15, &w, [&] {
        auto* dialog = qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!dialog)
            return;
        affinityShown = dialog->windowTitle() == "Processor Affinity" &&
                        dialog->findChildren<QCheckBox*>().size() > 1;
        dialog->reject();
    });
    w.act(row, "affinity");
    ensure(affinityShown, "Missing affinity controls");
    QTimer::singleShot(15, &w, [&] {
        auto* dialog = qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!dialog)
            return;
        auto* preview = dialog->findChild<QPlainTextEdit*>();
        bool lateForkWarning = false;
        for (auto* text : dialog->findChildren<QLabel*>())
            lateForkWarning |= text->text().contains("New children will also be ended");
        treeShown = lateForkWarning && preview && preview->toPlainText().contains(S::number(pid));
        for (auto* b : dialog->findChildren<QPushButton*>())
            if (b->isDefault() && b->text() == "Cancel")
                defaultCancel = true;
        dialog->reject();
    });
    w.act(row, "kill_tree");
    ensure(defaultCancel && treeShown,
           "Tree confirmation did not preview the child or default to Cancel");
    ensure(child.state() == QProcess::Running, "Cancel affected child");
    QTimer::singleShot(15, &w, [&] {
        auto* dialog = qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!dialog)
            return;
        if (dialog->windowTitle() == "Task Manager – End Process" && child.processId() == pid)
            dialog->accept();
        else
            dialog->reject();
    });
    w.act(row, "kill");
    waitFor([&] { return child.state() == QProcess::NotRunning; }, "Disposable child did not exit");
    ensure(child.exitStatus() == QProcess::CrashExit, "Expected a native forced process end");
    waitFor([&] { return !w.index.contains(pid); }, "Exited child still displayed");
}
#endif
int main(int argc, char** argv) {
    if (argc == 2 && QByteArray(argv[1]) == "--test-child") {
        QThread::sleep(15);
        return 0;
    }
    QGuiApplication::setHighDpiScaleFactorRoundingPolicy(
        Qt::HighDpiScaleFactorRoundingPolicy::PassThrough);
    QApplication app(argc, argv);
    QTemporaryDir profile;
    if (!profile.isValid())
        return 2;
    app.setProperty("isolated", true);
    app.setOrganizationName("ClassicTaskManagerTests");
    app.setApplicationName("Qt6Tests");
    QSettings::setDefaultFormat(QSettings::IniFormat);
    QSettings::setPath(QSettings::IniFormat, QSettings::UserScope, profile.path());
    initStyle();
    try {
        Manager w;
        w.show();
        w.activateWindow();
        waitFor([&] { return !w.snapshot["processes"].toArray().isEmpty(); },
                "No process measurements");
        auto* pause = action(w, "Paused");
        ensure(pause, "Update Speed menu missing");
        pause->trigger();
        ensure(w.paused(), "Pause failed");
        verifyPausedRefresh(w);
        verifyMerge(w);
        verifyViews(w);
#ifdef Q_OS_LINUX
        verifyControls(w);
#endif
        std::cout << "Desktop interactions passed at device pixel ratio " << w.devicePixelRatioF()
                  << std::endl;
        w.close();
        QSettings saved;
        saved.setValue("tab", 6);
        saved.setValue("combined", "stacked");
        saved.setValue("speed", 0);
        {
            Manager restored;
            ensure(restored.combined->mode == Layout::Rows &&
                       restored.tabs->currentWidget() == restored.perf,
                   "Did not restore a combined GPU page");
        }
        saved.setValue("combined", "separate");
        Manager upgraded;
        ensure(upgraded.tabs->currentWidget() == upgraded.gpu, "Legacy GPU tab changed on upgrade");
    } catch (const std::exception& e) {
        std::cerr << e.what() << std::endl;
        return 1;
    }
    return 0;
}
