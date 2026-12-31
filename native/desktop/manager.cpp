#include "manager.h"
#include "columns.h"
#include <utility>
namespace ctm {
static Row decode(char* data) {
    std::unique_ptr<char, decltype(&ctm_release)> holder(data, &ctm_release);
    auto doc = QJsonDocument::fromJson(QByteArray(data));
    return doc.isObject()
               ? doc.object()
               : Row{{"ok", false}, {"error", "No usable response from the monitoring engine."}};
}
Row request(Row data) {
    return decode(ctm_action(QJsonDocument(data).toJson(QJsonDocument::Compact).constData()));
}
Row target(S op, const Row& r) {
    return {{"op", op}, {"pid", r["pid"]}, {"start", r["start"]}};
}
bool actionable(const Row& r) {
    auto pid = r["pid"].toInteger();
    return !r["protected"].toBool() && pid > 1 && pid != qApp->applicationPid() &&
           !r["kernel"].toBool() && !missing(r["start"]) &&
           !QStringList{"X", "Z", "x"}.contains(str(r["state"]));
}
Manager::Manager() : Classic(nullptr, "Task Manager", false) {
    setMinimumSize(630, 498);
    bar = new QMenuBar;
    bar->setNativeMenuBar(false);
    content->addWidget(bar);
    wrapper = new QWidget;
    pad = column(wrapper, 0);
    pad->setContentsMargins(6, 5, 6, 6);
    tabs = new Tabs;
    pad->addWidget(tabs);
    content->addWidget(wrapper, 1);
    pages();
    menus();
    setupTray();
    status = new QWidget;
    auto* line = horizontal(status, 0, 2);
    for (int weight : {10, 12, 12, 21}) {
        auto* l = label("—");
        l->setFrameStyle(int(QFrame::Panel) | int(QFrame::Sunken));
        l->setLineWidth(1);
        l->setIndent(4);
        l->setFixedHeight(20);
        labels << l;
        line->addWidget(l, weight);
    }
    line->addWidget(new QSizeGrip(this));
    content->addWidget(status);
    for (auto* t : tables) {
        auto state = prefs.value("columns/" + t->name).toByteArray();
        if (!state.isEmpty())
            t->horizontalHeader()->restoreState(state);
        t->menu = [this, t](Row r, QPoint p) { context(t, r, p); };
    }
    connect(tabs, &QTabWidget::currentChanged, this, [this] { tabChanged(); });
    // Retain the v0.1 and original Python preference IDs for upgrades and rollbacks.
    const int old = std::clamp(prefs.value("tab", 3).toInt(), 0, 7);
    const int originalOrder[] = {0, 1, 2, 3, 5, 6, 4, 7};
    const auto saved = prefs.value("combined").toString();
    if (saved == "side-by-side" || saved == "stacked")
        combined->setMode(saved == "stacked" ? Layout::Rows : Layout::Columns);
    selectPage(originalOrder[old]);
    tabChanged();
    buttonsChanged();
    setWindowFlag(Qt::WindowStaysOnTopHint, top->isChecked());
    resize(823, 603);
    if (!restoreGeometry(prefs.value("geometry").toByteArray())) {
        QScreen* display = QGuiApplication::screenAt(QCursor::pos());
        if (!display)
            display = QGuiApplication::primaryScreen();
        move(display->availableGeometry().center() - rect().center());
    }
    qApp->installEventFilter(this);
    sampler.setMaxThreadCount(1);
    sampler.setExpiryTimeout(-1);
    defer.setSingleShot(true);
    defer.setInterval(80);
    connect(&defer, &QTimer::timeout, this, &Manager::applyWhenIdle);
    watcher.setObjectName("System sample");
    connect(&watcher, &QFutureWatcher<Row>::finished, this, [this] {
        sampling = false;
        if (closing)
            return;
        waiting = watcher.result();
        if (forceQueued) {
            forceQueued = false;
            poll(true);
        }
        applyWhenIdle();
    });
    connect(&timer, &QTimer::timeout, this, [this] { poll(); });
    speed(prefs.value("speed", 1000).toInt());
}
Manager::~Manager() {
    qApp->removeEventFilter(this);
    sampler.waitForDone();
    ctm_free(core);
}
void Manager::applyWhenIdle() {
    if (closing || waiting.isEmpty())
        return;
    // Keep the most recent sample during a menu or mouse gesture. Moving
    // rows mid-click is unsafe, and a paused display has no next tick.
    if (QApplication::mouseButtons() || QApplication::activePopupWidget()) {
        if (!defer.isActive())
            defer.start();
        return;
    }
    defer.stop();
    auto s = std::exchange(waiting, Row{});
    if (s.contains("error")) {
        setWindowTitle("Task Manager – " + str(s["error"]));
        return;
    }
    setWindowTitle(paused() ? "Task Manager – Paused" : "Task Manager");
    apply(std::move(s));
}
void Manager::poll(bool force) {
    if (closing)
        return;
    // Coalesce forced refreshes but do not queue slow timer ticks.
    if (sampling) {
        forceQueued |= force;
        return;
    }
    sampling = true;
    watcher.setFuture(QtConcurrent::run(&sampler, [this, force] {
        if (!core)
            core = ctm_new();
        return decode(force ? ctm_sample_force(core) : ctm_sample(core));
    }));
}
void Manager::speed(int ms) {
    timer.stop();
    if (ms > 0) {
        timer.start(ms);
        poll();
    }
    setWindowTitle(ms ? "Task Manager" : "Task Manager – Paused");
}
void Manager::pages() {
    auto page = [this](S title) {
        auto* widget = new QWidget;
        tabs->addTab(widget, title);
        return column(widget, 9, 8);
    };
    auto* appsPage = page("Applications");
    apps = new Table("Applications", W_COLUMNS, {"xid", "pid", "start"}, "title", false, true);
    apps->horizontalHeader()->setStretchLastSection(true);
    appError = label();
    appError->hide();
    appsPage->addWidget(appError);
    appsPage->addWidget(apps, 1);
    auto* controls = horizontal();
    controls->addStretch();
    endTask = button("&End Task", [this] { windowAction("close", apps->selected()); });
    switchTo = button("&Switch To", [this] { windowAction("switch", apps->selected()); });
    for (auto* b : {endTask, switchTo, button("&New Task...", [this] { runTask(this); })}) {
        b->setMinimumWidth(94);
        controls->addWidget(b);
    }
    appsPage->addLayout(controls);
    connect(apps, &QTableView::doubleClicked, this,
            [this] { windowAction("switch", apps->selected()); });

    auto* processPage = page("Processes");
    proc = new Table("Processes", P_COLUMNS, {"pid", "start"}, "cpu", true);
    processPage->addWidget(proc, 1);
    controls = horizontal();
    allUsers = new QCheckBox("Show processes from all &users");
    allUsers->setChecked(prefs.value("allUsers", true).toBool());
    controls->addWidget(allUsers);
    findProc = field("Find process  (Ctrl+F)");
    findProc->setToolTip("Search process name, path or owner. Try pid:123, ppid:123 or uid:1000.");
    controls->addWidget(findProc, 1);
    controls->addStretch();
    endTree = button("End Process &Tree", [this] { act(proc->item(), "kill_tree"); });
    endProc = button("&End Process", [this] { act(proc->item(), "kill"); });
    controls->addWidget(endTree);
    controls->addWidget(endProc);
    processPage->addLayout(controls);
    connect(proc, &QTableView::doubleClicked, this, [this] { properties(proc->item()); });
    connect(allUsers, &QCheckBox::toggled, this, &Manager::filterProcesses);
    connect(findProc, &QLineEdit::textChanged, this, &Manager::filterProcesses);
    connect(findProc, &QLineEdit::returnPressed, this, [this] {
        if (proc->modelData->rowCount()) {
            proc->selectRow(0);
            proc->setFocus();
        }
    });

    auto* servicePage = page("Services");
    svc = new Table("Services", S_COLUMNS, {"scope", "name"}, "name");
    svcError = label();
    svcError->setWordWrap(true);
    svcError->hide();
    servicePage->addWidget(svcError);
    servicePage->addWidget(svc, 1);
    controls = horizontal();
    findSvc = field("Find service  (Ctrl+F)");
    controls->addWidget(findSvc);
    controls->addStretch();
    for (S op : {"Start", "Stop", "Restart"}) {
        auto* b = button(op + " Service", [this, op] { service(svc->item(), op.toLower()); });
        svcButtons << b;
        controls->addWidget(b);
    }
    servicePage->addLayout(controls);
    connect(svc, &QTableView::doubleClicked, this, [this] { goPid(svc->item()["pid"]); });
    connect(findSvc, &QLineEdit::textChanged, this, &Manager::filterServices);
    perf = new Performance(this);
    tabs->addTab(perf, "Performance");
    gpu = new Graphics(this);
    tabs->addTab(gpu, "GPU");
    combined = new Combined(this);
    net = new Networking(this);
    tabs->addTab(net, "Networking");

    auto* userPage = page("Users");
    users = new Table("Users", U_COLUMNS, {"sid", "leader"}, "name");
    userPage->addWidget(users, 1);
    controls = horizontal();
    controls->addStretch();
    for (S op : {"Show Processes", "Switch To", "Lock", "Log Off..."}) {
        auto* b = button(op, [this, op] { user(users->item(), op); });
        controls->addWidget(b);
        userButtons << b;
    }
    userPage->addLayout(controls);
    drives = new Drives;
    tabs->addTab(drives, "Drives");
    tables = {apps, proc, svc, net->apps, net->adapters, users, gpu->table, drives->table};
    for (auto* t : {apps, proc, svc, users})
        t->changed = [this] { buttonsChanged(); };
}
void Manager::menus() {
    auto* file = bar->addMenu("&File");
    command(file, "&New Task (Run...)", [this] {
        runTask(this);
    })->setShortcut(QKeySequence("Ctrl+N"));
    file->addSeparator();
    command(file, "E&xit Task Manager", [this] { close(); })->setShortcut(QKeySequence("Alt+F4"));
    auto* opts = bar->addMenu("&Options");
    auto option = [this](QMenu* m, S name, S key, bool initial) {
        auto* a = m->addAction(name);
        a->setCheckable(true);
        a->setChecked(prefs.value(key, initial).toBool());
        return a;
    };
    top = option(opts, "&Always On Top", "top", false);
    connect(top, &QAction::toggled, this, [this](bool on) {
        setWindowFlag(Qt::WindowStaysOnTopHint, on);
        show();
    });
    minSwitch = option(opts, "&Minimize On Use", "minSwitch", true);
    trayHide = option(opts, "&Hide When Minimized", "trayHide", false);
    opts->addSeparator();
    kernelThreads = option(opts, "Show &Kernel Threads", "kernelThreads", false);
#ifndef Q_OS_LINUX
    kernelThreads->setVisible(false);
#endif
    connect(kernelThreads, &QAction::toggled, this, &Manager::filterProcesses);
    auto* view = bar->addMenu("&View");
    command(view, "&Refresh Now", [this] { poll(true); })->setShortcut(Qt::Key_F5);
    auto* speeds = view->addMenu("&Update Speed");
    auto* group = new QActionGroup(this);
    for (auto entry :
         QList<QPair<S, int>>{{"&High", 500}, {"&Normal", 1000}, {"&Low", 4000}, {"&Paused", 0}}) {
        auto* a = command(speeds, entry.first, [this, entry] { speed(entry.second); });
        group->addAction(a);
        a->setCheckable(true);
        a->setChecked(prefs.value("speed", 1000).toInt() == entry.second);
    }
    view->addSeparator();
    selectColumns = command(view, "Select &Columns...", [this] {
        if (current())
            current()->columns();
    });
    tempAction = command(view, "Temperatures...", [this] { temperatures(); });
    tempAction->setVisible(false);
    cpuMenu = view->addMenu("CPU &History");
    group = new QActionGroup(this);
    total = command(cpuMenu, "&All CPUs (one graph)",
                    [this] { toggle(false, kernelTimes->isChecked()); });
    logical = command(cpuMenu, "&Logical CPUs (one graph per CPU)",
                      [this] { toggle(true, kernelTimes->isChecked()); });
    for (auto* a : {total, logical}) {
        group->addAction(a);
        a->setCheckable(true);
    }
    kernelTimes = option(view, "Show &Kernel Times", "kernelTimes", false);
    connect(kernelTimes, &QAction::triggered, this,
            [this](bool k) { toggle(logical->isChecked(), k); });
    cpuPopup = new QMenu(this);
    cpuPopup->addActions(group->actions());
    cpuPopup->addSeparator();
    cpuPopup->addAction(kernelTimes);
    toggle(prefs.value("perCore", false).toBool(), kernelTimes->isChecked());
    view->addSeparator();
    command(view, "&Resource Monitor...", [this] { resources(); });
    windowMenu = bar->addMenu("&Windows");
    connect(windowMenu, &QMenu::aboutToShow, this, [this] {
        windowMenu->clear();
        windows(windowMenu, apps->selected());
    });
    auto* help = bar->addMenu("&Help");
    command(help, "Task Manager &Help", [this] {
        message(
            this, "Task Manager Help",
            "Right-click a process for actions and details. Ctrl+F searches processes, services or "
            "network applications.\n\n"
            "Click + between Performance and GPU to combine their graphs. Drag the divider "
            "to resize, use the arrow to switch layouts or click − to separate.\n\n"
            "Right-click the CPU chart to see logical processors and kernel "
            "time. Hover for GHz. View → Temperatures lists available sensors.\n\nDouble-click a "
            "graph to switch compact mode. F5 refreshes measurements.");
    })->setShortcut(Qt::Key_F1);
    command(help, "&About Task Manager", [this] {
        message(this, "About Task Manager",
                S("Classic Task Manager ") + ctm_version() + "\n\n" +
                    QSysInfo::prettyProductName() + "\nRust core and Qt " + qVersion());
    });
    new QShortcut(QKeySequence("Ctrl+F"), this, [this] { find(); });
    new QShortcut(QKeySequence("Alt+Space"), this,
                  [this] { title->menu(mapToGlobal(QPoint(4, 24))); });
    new QShortcut(QKeySequence("Ctrl+Shift+F"), this, [this] { compact(); });
}
void Manager::setupTray() {
    if (qApp->property("isolated").toBool() || !QSystemTrayIcon::isSystemTrayAvailable()) {
        trayHide->setEnabled(false);
        return;
    }
    tray = new QSystemTrayIcon(windowIcon(), this);
    auto* menu = new QMenu(this);
    command(menu, "&Restore", [this] { restore(); });
    command(menu, "New &Task...", [this] { runTask(this); });
    menu->addAction(top);
    menu->addSeparator();
    command(menu, "E&xit Task Manager", [this] { close(); });
    tray->setContextMenu(menu);
    connect(tray, &QSystemTrayIcon::activated, this, [this](QSystemTrayIcon::ActivationReason why) {
        if (why == QSystemTrayIcon::Trigger || why == QSystemTrayIcon::DoubleClick)
            restore();
    });
    tray->show();
}
void Manager::restore() {
    if (isMinimized())
        showNormal();
    show();
    raise();
    activateWindow();
}
void Manager::changeEvent(QEvent* e) {
    Classic::changeEvent(e);
    if (e->type() == QEvent::WindowStateChange && tray && trayHide->isChecked() && isMinimized())
        QTimer::singleShot(0, this, [this] {
            if (isMinimized())
                hide();
        });
}
void Manager::buttonsChanged() {
    auto n = apps->selected().size();
    endTask->setEnabled(n > 0);
    switchTo->setEnabled(n == 1);
    bool available = actionable(proc->item());
    endProc->setEnabled(available);
    endTree->setEnabled(available);
    Row unit = svc->item();
    bool active = unit["active"] == "active";
    for (int i = 0; i < svcButtons.size(); i++)
        svcButtons[i]->setEnabled(!unit.isEmpty() && (i == 2 || active == (i == 1)));
    for (auto* b : userButtons)
        b->setEnabled(!users->item().isEmpty());
}
Table* Manager::current() const {
    switch (tabs->currentIndex()) {
    case 0:
        return apps;
    case 1:
        return proc;
    case 2:
        return svc;
    case 3:
        return combined->merged() && !gpu->clients->isHidden() && !gpu->table->isHidden()
                   ? gpu->table
                   : nullptr;
    case 4:
        return gpu->table;
    case 5:
        return net->tabs->currentIndex() ? net->adapters : net->apps;
    case 6:
        return users;
    case 7:
        return drives->table;
    default:
        return nullptr;
    }
}
void Manager::selectPage(int index) {
    if (index == tabs->indexOf(gpu) && combined->merged())
        tabs->setCurrentWidget(perf);
    else
        tabs->setCurrentIndex(index);
}
void Manager::tabChanged() {
    auto* t = current();
    windowMenu->menuAction()->setVisible(t == apps);
    selectColumns->setVisible(t != nullptr);
    cpuMenu->menuAction()->setVisible(tabs->currentWidget() == perf);
    kernelTimes->setVisible(tabs->currentWidget() == perf &&
                            snapshot["cpu"].toArray().at(0).toArray().at(1).isDouble());
    if (t == proc)
        filterProcesses();
    else if (t == svc)
        filterServices();
}
void Manager::find() {
    auto* t = current();
    if (t != svc && t != net->apps)
        tabs->setCurrentIndex(1);
    QLineEdit* edit = t == svc ? findSvc : t == net->apps ? net->search : findProc;
    edit->setFocus();
    edit->selectAll();
}
void Manager::filterProcesses() {
    auto data = rows(snapshot["processes"]);
    auto q = findProc->text().trimmed();
    static const QRegularExpression pattern("^(pid|ppid|uid|session|user):(.+)$",
                                            QRegularExpression::CaseInsensitiveOption);
    auto match = pattern.match(q);
    data.removeIf([&](const Row& r) {
        if (!allUsers->isChecked() && r["uid"] != snapshot.value("uid"))
            return true;
        if (!kernelThreads->isChecked() && r["kernel"].toBool())
            return true;
        if (q.isEmpty())
            return false;
        if (match.hasMatch())
            return str(r[match.captured(1).toLower()]) != match.captured(2);
        for (S key : {"name", "pid", "user", "exe", "command"})
            if (str(r[key]).contains(q, Qt::CaseInsensitive))
                return false;
        return true;
    });
    proc->fill(data);
}
void Manager::filterServices() {
    auto data = rows(snapshot["services"]);
    auto q = findSvc->text().trimmed();
    if (!q.isEmpty())
        data.removeIf([&](const Row& r) {
            return !(str(r["name"]) + " " + str(r["description"]) + " " + str(r["pid"]))
                        .contains(q, Qt::CaseInsensitive);
        });
    svc->fill(data);
}
void Manager::toggle(bool perCore, bool kernel) {
    logical->setChecked(perCore);
    total->setChecked(!perCore);
    kernelTimes->setChecked(kernel);
    perf->toggle(perCore, kernel);
}
void Manager::compact() {
    small = !small;
    for (QWidget* w : QList<QWidget*>{title, bar, tabs->tabBar(), status})
        w->setVisible(!small);
    perf->compact(small);
    if (combined->merged())
        combined->updateView(small);
    if (small) {
        normal = size();
        pad->setContentsMargins(0, 0, 0, 0);
        setMinimumSize(260, 210);
    } else {
        pad->setContentsMargins(6, 5, 6, 6);
        setMinimumSize(630, 498);
        resize(normal);
    }
}
bool Manager::eventFilter(QObject* obj, QEvent* e) {
    auto* w = qobject_cast<QWidget*>(obj);
    if (!w || w->window() != this)
        return false;
    if (e->type() == QEvent::ContextMenu && tabs->currentWidget() == perf &&
        (w == perf->cpu || w == perf->cpuBox || perf->cpuBox->isAncestorOf(w))) {
        cpuPopup->popup(static_cast<QContextMenuEvent*>(e)->globalPos());
        return true;
    }
    if (e->type() == QEvent::MouseButtonDblClick || e->type() == QEvent::MouseButtonPress) {
        auto* me = static_cast<QMouseEvent*>(e);
        if (me->button() != Qt::LeftButton)
            return false;
        bool chart = dynamic_cast<Graph*>(w) || dynamic_cast<Meter*>(w);
        if (e->type() == QEvent::MouseButtonDblClick &&
            (chart || w == wrapper || w == tabs || w == perf || w == tabs->tabBar() ||
             w == status || (small && (w == this || w == body || w == tabs->currentWidget())))) {
            compact();
            return true;
        }
        if (small && (chart || w == wrapper || w == tabs || w == perf))
            windowHandle()->startSystemMove();
    }
    if (e->type() != QEvent::KeyPress)
        return false;
    auto* k = static_cast<QKeyEvent*>(e);
    if (k->key() == Qt::Key_Escape) {
        auto* f = qobject_cast<QLineEdit*>(obj);
        if (f && !f->text().isEmpty())
            f->clear();
        else if (small)
            compact();
        else
            close();
        return true;
    }
    auto* t = current();
    if (!t || (w != t && w != t->viewport()))
        return false;
    bool del = k->key() == Qt::Key_Delete;
    if (del || k->key() == Qt::Key_Enter || k->key() == Qt::Key_Return) {
        auto row = t->item();
        if (row.isEmpty() || k->isAutoRepeat())
            return true;
        if (t == apps)
            windowAction(del ? "close" : "switch", apps->selected());
        else if (t == proc || t == gpu->table) {
            if (del)
                act(row, k->modifiers() & Qt::ShiftModifier ? "kill_tree" : "kill");
            else
                properties(row);
        } else if (t == net->apps && !del)
            properties(process(row));
        else if (t == svc && !del)
            goPid(row["pid"]);
        return true;
    }
    return false;
}
void Manager::apply(Row s) {
    snapshot = std::move(s);
    index.clear();
    auto data = rows(snapshot["processes"]);
    index.reserve(data.size());
    for (const auto& r : data)
        index.insert(r["pid"].toInteger(), r);
    perf->sample(snapshot, small);
    kernelTimes->setVisible(tabs->currentWidget() == perf &&
                            snapshot["cpu"].toArray().at(0).toArray().at(1).isDouble());
    tempAction->setVisible(!snapshot["temperatures"].toArray().isEmpty());
    net->sample(snapshot);
    gpu->sample(snapshot, index);
    drives->sample(snapshot);
    auto windows = rows(snapshot["windows"]);
    windows.removeIf([](const Row& r) { return r["pid"].toInteger() == qApp->applicationPid(); });
    apps->fill(windows);
    S warning = str(snapshot["window_error"]);
    appError->setText(warning);
    appError->setVisible(!warning.isEmpty());
    if (current() == proc)
        filterProcesses();
    if (current() == svc)
        filterServices();
    users->fill(rows(snapshot["users"]));
    QStringList warnings;
    for (auto w : snapshot["warnings"].toArray())
        warnings << str(w);
    svcError->setText(warnings.join("  "));
    svcError->setVisible(!warnings.isEmpty());
    auto cpu = num(snapshot["cpu"].toArray().at(0).toArray().at(0)), gpuValue = double(NAN);
    for (auto d : rows(snapshot["gpus"]))
        if (d["gpu"].isDouble())
            gpuValue = std::fmax(gpuValue, num(d["gpu"]));
    auto mem = snapshot["mem"].toObject();
    QStringList values = {"Processes: " + S::number(data.size()), "CPU Usage: " + pct(cpu),
                          "GPU Usage: " + pct(gpuValue),
                          "Commit Charge: " + unit(std::floor(num(mem["Committed_AS"]) / 1048576)) +
                              "M / " + unit(std::floor(num(mem["CommitLimit"]) / 1048576)) + "M"};
    if (!mem["Committed_AS"].isDouble() || !mem["CommitLimit"].isDouble())
        values[3] = "Physical Memory: " + sizeText(num(mem["InUse"])) + " / " +
                    sizeText(num(mem["MemTotal"]));
    for (int i = 0; i < 4; i++)
        labels[i]->setText(values[i]);
    labels[3]->setToolTip("Physical Memory: " + sizeText(num(mem["InUse"])) + " / " +
                          sizeText(num(mem["MemTotal"])));
    if (tray) {
        tray->setIcon(icon(std::isfinite(cpu) ? cpu : 0));
        tray->setToolTip(values.join("\n"));
    }
    panels.removeIf([](const auto& p) { return !p; });
    for (const auto& p : std::as_const(panels))
        if (p && p->isVisible())
            p->sample();
}
void Manager::closeEvent(QCloseEvent* e) {
    if (actions > 0) {
        e->ignore();
        setWindowTitle("Task Manager – Waiting for action to finish");
        QTimer::singleShot(300, this, [this] { close(); });
        return;
    }
    closing = true;
    timer.stop();
    defer.stop();
    qApp->removeEventFilter(this);
    if (tray)
        tray->hide();
    if (small)
        compact();
    for (auto p : std::as_const(panels))
        if (p)
            p->close();
    prefs.setValue("geometry", saveGeometry());
    const int storedOrder[] = {0, 1, 2, 3, 6, 4, 5, 7};
    prefs.setValue("tab", storedOrder[tabs->currentIndex()]);
    prefs.setValue("speed", timer.interval() ? timer.interval() : 1000);
    prefs.setValue("top", top->isChecked());
    prefs.setValue("trayHide", trayHide->isChecked());
    prefs.setValue("minSwitch", minSwitch->isChecked());
    prefs.setValue("kernelThreads", kernelThreads->isChecked());
    prefs.setValue("allUsers", allUsers->isChecked());
    prefs.setValue("perCore", logical->isChecked());
    prefs.setValue("kernelTimes", kernelTimes->isChecked());
    prefs.setValue("virtual", net->virt->isChecked());
    prefs.setValue("networkLocal", net->local->isChecked());
    for (auto* t : tables)
        prefs.setValue("columns/" + t->name, t->horizontalHeader()->saveState());
    prefs.sync();
    e->accept();
}
} // namespace ctm
