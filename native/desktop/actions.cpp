#include "manager.h"

namespace ctm {
Row Manager::process(const Row& r) const {
    if (missing(r["pid"]) || missing(r["start"]))
        return {};
    auto current = index.value(r["pid"].toInteger());
    return current.value("start") == r["start"] ? current : Row{};
}
void Manager::go(const Row& r) {
    auto active = process(r);
    if (active.isEmpty()) {
        message(this, "Task Manager", "The original process is no longer available.");
        return;
    }
    goPid(active["pid"], active["start"]);
}
void Manager::goPid(Val pid, Val start) {
    if (missing(pid))
        return;
    auto r = index.value(pid.toInteger());
    if (r.isEmpty() || (!missing(start) && r.value("start") != start)) {
        message(this, "Task Manager", "The selected process is no longer available.");
        return;
    }
    if (r["uid"] != snapshot.value("uid"))
        allUsers->setChecked(true);
    if (r["kernel"].toBool())
        kernelThreads->setChecked(true);
    findProc->clear();
    tabs->setCurrentIndex(1);
    filterProcesses();
    proc->pick("pid", pid, r["start"]);
    proc->setFocus();
    raise();
    activateWindow();
}
static QString trustedHelper() {
#ifdef Q_OS_LINUX
    for (S base : {"/usr/libexec/", "/usr/local/libexec/"}) {
        S path = base + "classic-task-manager/ctm-control";
        QFileInfo f(path);
        if (!f.isFile() || !f.isExecutable())
            continue;
        bool ok = true;
        for (;;) {
            if (f.isSymLink() || f.ownerId() != 0 || f.permission(QFile::WriteGroup) ||
                f.permission(QFile::WriteOther)) {
                ok = false;
                break;
            }
            if (f.absoluteFilePath() == "/")
                break;
            f = QFileInfo(f.absolutePath());
        }
        if (ok)
            return path;
    }
#endif
    return {};
}
void Manager::execute(Row payload) {
    auto* job = new QFutureWatcher<Row>(this);
    actions++;
    connect(job, &QFutureWatcher<Row>::finished, this, [this, job, payload] {
        auto response = job->result();
        job->deleteLater();
        actions--;
        poll(true);
        if (response["ok"].toBool()) {
            if (payload["op"] == "window" && payload["action"] == "switch" && minSwitch->isChecked())
                showMinimized();
            return;
        }
        auto error = str(response["error"]);
        bool denial = error.contains("(os error 1)") || error.contains("(os error 13)");
        static const QStringList allowed{"kill",     "kill_tree", "terminate", "nice",
                                         "affinity", "resume",    "suspend"};
        if (denial && allowed.contains(str(payload["op"]))) {
            auto helper = trustedHelper();
            if (!helper.isEmpty() &&
                message(this, "Access Denied",
                        error + "\n\nAuthenticate for this action on PID " + str(payload["pid"]) + "?",
                        "Continue")) {
                auto* proc = new QProcess(this);
                actions++;
                auto done = [this, proc](bool ok) {
                    if (proc->property("done").toBool())
                        return;
                    proc->setProperty("done", true);
                    actions--;
                    proc->deleteLater();
                    poll(true);
                    if (!ok) {
                        auto text = QString::fromUtf8(proc->readAllStandardError()).left(1000);
                        message(this, "Task Manager",
                                text.isEmpty() ? "Authentication or action failed." : text);
                    }
                };
                connect(proc, &QProcess::finished, this, [done](int code, QProcess::ExitStatus status) {
                    done(code == 0 && status == QProcess::NormalExit);
                });
                connect(proc, &QProcess::errorOccurred, this, [done](auto error) {
                    if (error == QProcess::FailedToStart)
                        done(false);
                });
                proc->start("/usr/bin/pkexec",
                            {helper, S::fromUtf8(QJsonDocument(payload).toJson(QJsonDocument::Compact))});
                return;
            }
        }
        message(this, "Task Manager", error.left(1600));
    });
    job->setFuture(QtConcurrent::run([payload] { return request(payload); }));
}
static Array affinity(QWidget* parent, const Row& r, const Array& ids) {
    auto result = request(target("get_affinity", r));
    if (!result["ok"].toBool()) {
        message(parent, "Processor Affinity", str(result["error"]));
        return {};
    }
    Classic d(parent, "Processor Affinity");
    d.resize(550, std::min(512, 165 + 32 * (int(ids.size()) + 5) / 6));
    d.content->addWidget(label("Which processors are allowed to run “" + str(r["name"]) + "”?"));
    auto* all = new QCheckBox("<All Processors>");
    d.content->addWidget(all);
    auto* area = new QScrollArea;
    auto* pane = new QWidget;
    auto* grid = new QGridLayout(pane);
    QList<QCheckBox*> choices;
    auto selected = result["data"].toArray();
    for (int i = 0; i < ids.size(); i++) {
        auto id = ids.at(i);
        auto* box = new QCheckBox("CPU " + str(id));
        box->setChecked(selected.contains(id));
        choices << box;
        grid->addWidget(box, i / 6, i % 6);
    }
    area->setWidget(pane);
    area->setWidgetResizable(true);
    d.content->addWidget(area, 1);
    d.buttons();
    auto* ok = d.findChild<QPushButton*>();
    auto refresh = [choices, all, ok] {
        auto n =
            std::count_if(choices.cbegin(), choices.cend(), [](auto* box) { return box->isChecked(); });
        all->setChecked(n == choices.size());
        ok->setEnabled(n > 0);
    };
    for (auto* box : choices)
        QObject::connect(box, &QCheckBox::toggled, &d, refresh);
    QObject::connect(all, &QCheckBox::clicked, &d, [choices, refresh](bool on) {
        for (auto* box : choices) {
            QSignalBlocker blocker(box);
            box->setChecked(on);
        }
        refresh();
    });
    refresh();
    if (!d.exec())
        return {};
    Array cpus;
    for (int i = 0; i < choices.size(); i++)
        if (choices[i]->isChecked())
            cpus.append(ids.at(i));
    return cpus;
}
static const QList<QPair<S, int>>& priorityClasses() {
    static const QList<QPair<S, int>> levels{{"High", -10}, {"Above Normal", -5},
                                             {"Normal", 0}, {"Below Normal", 5},
#ifndef Q_OS_WIN
                                             {"Low", 10},
#endif
                                             {"Idle", 19}};
    return levels;
}
void Manager::act(Row r, S op, Val value) {
    if (!actionable(r) || process(r).isEmpty()) {
        message(this, "Task Manager", "The original process exited or is protected.");
        return;
    }
    Row payload = target(op, r);
    if (op == "affinity") {
        auto cpus = affinity(this, r, snapshot["cpu_ids"].toArray());
        if (cpus.isEmpty())
            return;
        payload["value"] = cpus;
    } else if (op != "resume") {
        S tag = str(r["name"]) + " (PID " + str(r["pid"]) + ")", heading, body, detail;
        if (op == "kill_tree") {
            auto result = request(target("tree", r));
            if (!result["ok"].toBool()) {
                message(this, "Task Manager", str(result["error"]));
                return;
            }
            auto tree = rows(result["data"]);
            if (tree.isEmpty())
                return;
            heading = "End Process Tree";
            body = "End " + tag + " and all its descendants?\n\nThe tree currently contains " +
                   S::number(tree.size()) +
                   " processes. New children will also be ended. Unsaved work will be lost.";
            for (auto child : tree)
                detail += str(child["pid"]).rightJustified(8) + "     " + str(child["name"]) + "\n";
        } else if (op == "kill") {
            heading = "End Process";
            body = "End " + tag + " immediately? Unsaved work will be lost.";
        } else if (op == "terminate") {
            heading = "Terminate";
            body = "Request termination of " + tag + "?";
        } else if (op == "suspend") {
            heading = "Suspend";
            body =
                "Suspend " + tag + "? It will stop responding until resumed. Its memory stays allocated.";
        } else if (op == "nice") {
            heading = "Change Priority";
#ifdef Q_OS_WIN
            for (const auto& entry : priorityClasses())
                if (entry.second == value.toInt())
                    body = "Change the priority class of " + tag + " to " + entry.first + "?";
            if (body.isEmpty())
                return;
#else
            body = "Change the priority of " + tag + " to nice " + str(value) + "?";
#endif
            payload["value"] = value;
        } else
            return;
        auto context = str(r["command"]);
        if (context.isEmpty())
            context = str(r["exe"]);
        if (!context.isEmpty())
            body += "\n\n" + (context.size() > 185 ? context.left(182) + "…" : context);
        if (!str(r["engine"]).isEmpty() && (op == "terminate" || op.startsWith("kill")))
            body += "\n\nThis ends the entire program, including its GPU work.";
        if (!message(this, "Task Manager – " + heading, body, heading, detail))
            return;
    }
    execute(payload);
}
void Manager::processMenu(Row r, QPoint pt) {
    if (missing(r["start"]))
        return;
    QMenu m;
    bool available = actionable(r);
    auto add = [&](S name, S op, bool enabled = true) {
        command(&m, name, [this, r, op] { act(r, op); }, available && enabled);
    };
    add("&End Process\tDel", "kill");
    add("End Process &Tree\tShift+Del", "kill_tree");
    add("Request &Termination", "terminate");
    m.addSeparator();
    bool stopped = r["state"] == "T" || r["state"] == "t" || r["status"] == "Stopped";
    add("&Suspend Process", "suspend", !stopped);
    // Some native process APIs omit stop state (notably Win32). Keep the
    // paired Resume action available whenever that state is unknown.
    add("&Resume Process", "resume", stopped || missing(r["state"]));
    auto* priority = m.addMenu("Set &Priority");
    priority->setEnabled(available);
    for (auto entry : priorityClasses()) {
        auto text = entry.first;
#ifndef Q_OS_WIN
        text += "  (" + S::number(entry.second) + ")";
#endif
        auto* a = command(priority, text, [this, r, entry] { act(r, "nice", entry.second); });
        a->setCheckable(r["nice"].isDouble());
        a->setChecked(r["nice"] == entry.second);
    }
#ifndef Q_OS_MACOS
    add("Set &Affinity...", "affinity");
#endif
    m.addSeparator();
    command(&m, "Show Process &Tree...", [this, r] { tree(r); });
    Row parent = index.value(r["ppid"].toInteger());
    command(
        &m, "Go To Parent Process", [this, parent] { go(parent); },
        !parent.isEmpty() && parent["start"].toInteger() <= r["start"].toInteger());
    if (current() == gpu->table)
        command(&m, "&Go To Process", [this, r] { go(r); });
    else
        command(
            &m, "Go To &GPU",
            [this, r] {
                if (process(r).isEmpty())
                    return;
                const auto cards = rows(snapshot["gpus"]);
                for (int i = 0; i < cards.size(); i++)
                    if (cards[i]["processes"].toObject().contains(str(r["pid"]))) {
                        selectPage(tabs->indexOf(gpu));
                        gpu->selectDevice(i);
                        if (combined->merged())
                            combined->openClients();
                        gpu->table->pick("pid", r["pid"], r["start"]);
                        gpu->table->setFocus();
                        return;
                    }
            },
            !str(r["engine"]).isEmpty());
    const auto services = rows(snapshot["services"]);
    command(
        &m, "Go To Ser&vice",
        [this, r] {
            if (!process(r).isEmpty()) {
                findSvc->clear();
                tabs->setCurrentIndex(2);
                svc->pick("pid", r["pid"]);
            }
        },
        std::any_of(services.begin(), services.end(),
                    [&](const Row& service) { return service["pid"] == r.value("pid"); }));
    m.addSeparator();
    command(
        &m, "Open &File Location",
        [r] { QDesktopServices::openUrl(QUrl::fromLocalFile(QFileInfo(str(r["exe"])).absolutePath())); },
        !str(r["exe"]).isEmpty());
    command(&m, "Copy P&ID", [r] { QApplication::clipboard()->setText(str(r["pid"])); });
    command(&m, "P&roperties\tAlt+Enter", [this, r] { properties(r); });
    m.exec(pt);
}
void Manager::windows(QMenu* menu, Rows selected) {
    bool one = selected.size() == 1, any = !selected.isEmpty();
    Row first = selected.value(0);
    bool verified = one && first["verified"].toBool() && !process(first).isEmpty();
    auto add = [=](S label, S action, bool enabled) {
        return command(
            menu, label, [this, action, selected] { windowAction(action, selected); }, enabled);
    };
    QFont bold = font();
    bold.setBold(true);
    add("&Switch To", "switch", one)->setFont(bold);
    add("&Bring To Front", "front", one);
    menu->addSeparator();
    add("Tile &Horizontally", "horizontal", selected.size() > 1);
    add("Tile &Vertically", "vertical", selected.size() > 1);
    add("&Cascade", "cascade", selected.size() > 1);
    menu->addSeparator();
    add("Mi&nimize", "minimize", any);
    add("Ma&ximize", "maximize", any);
    add("&Restore", "restore", any);
    menu->addSeparator();
    add("&End Task\tDel", "close", any);
    add("Force End &Process...", "kill", verified);
    add("End Process Tree...", "kill_tree", verified);
    add("&Go To Process", "process", verified);
}
void Manager::windowAction(S op, Rows selected) {
    if (selected.isEmpty())
        return;
    auto first = selected.first();
    if (op == "process" || op.startsWith("kill")) {
        if (!first["verified"].toBool() || selected.size() != 1)
            return;
        first.remove("icon_png");
        first["op"] = "window";
        first["action"] = "validate";
        auto response = request(first);
        if (!response["ok"].toBool()) {
            message(this, "Task Manager", str(response["error"]));
            return;
        }
        auto live = process(first);
        if (live.isEmpty()) {
            message(this, "Task Manager", "This window’s original process is no longer available.");
            return;
        }
        if (op == "process")
            go(live);
        else
            act(live, op);
        return;
    }
    if (op == "horizontal" || op == "vertical" || op == "cascade") {
        Array windows;
        for (auto r : selected) {
            r.remove("icon_png");
            windows.append(r);
        }
        execute({{"op", "arrange"}, {"action", op}, {"windows", windows}});
        return;
    }
    if ((op == "switch" || op == "front") && selected.size() != 1)
        return;
    for (auto r : selected) {
        r.remove("icon_png");
        r["op"] = "window";
        r["action"] = op;
        execute(r);
    }
}
void Manager::service(Row r, S op) {
    if (r.isEmpty())
        return;
    S name = op;
    name[0] = name.at(0).toUpper();
    if (!message(this, "Services",
                 name + " the " + str(r["scope"]).toLower() + " service " +
                     (str(r["unit"]).isEmpty() ? str(r["name"]) : str(r["unit"])) +
                     (op == "start" ? "?" : "?\n\nThis may interrupt running programs."),
                 name))
        return;
    r["op"] = "service";
    r["action"] = op;
    execute(r);
}
void Manager::user(Row r, S op) {
    if (r.isEmpty())
        return;
    if (op == "Show Processes") {
        allUsers->setChecked(true);
        if (!missing(r["uid"]))
            findProc->setText("uid:" + str(r["uid"]));
        else if (snapshot["platform"] == "windows")
            findProc->setText("session:" + str(r["sid"]));
        else
            findProc->setText("user:" + str(r["name"]));
        tabs->setCurrentIndex(1);
        return;
    }
    bool logoff = op.startsWith("Log Off");
    if (!message(
            this, "Users",
            op + " " + str(r["name"]) + " (session " + str(r["sid"]) + ")?" +
                (logoff ? "\n\nAll programs in that session will close. Unsaved data will be lost." : ""),
            op))
        return;
    r["op"] = "session";
    r["action"] = logoff ? "terminate-session" : op == "Lock" ? "lock-session" : "activate";
    execute(r);
}
void Manager::context(Table* t, Row r, QPoint pt) {
    if (t == proc || t == gpu->table) {
        processMenu(r, pt);
        return;
    }
    QMenu m;
    if (t == apps)
        windows(&m, t->selected());
    if (t == svc) {
        bool active = r["active"] == "active";
        for (S name : {"Start", "Stop", "Restart"})
            command(
                &m, name + " Service", [this, r, name] { service(r, name.toLower()); },
                name == "Restart" || active == (name == "Stop"));
        command(&m, "Go To &Process", [this, r] { goPid(r["pid"]); }, !missing(r["pid"]));
    }
    if (t == users)
        for (S name : {"Show Processes", "Switch To", "Lock", "Log Off..."})
            command(&m, name, [this, r, name] { user(r, name); });
    if (t == net->apps) {
        auto live = process(r);
        bool ok = !live.isEmpty();
        command(&m, "&Go To Process", [this, live] { go(live); }, ok);
        command(&m, "Show Process &Tree...", [this, live] { tree(live); }, ok);
        command(&m, "P&roperties", [this, live] { properties(live); }, ok);
        command(&m, "Process &Actions...", [this, live, pt] { processMenu(live, pt); }, ok);
    }
    if (t == net->apps || t == net->adapters)
        command(&m, "Network Connections...", [this] { resources(true); });
    if (!m.isEmpty())
        m.addSeparator();
    command(&m, "&Copy\tCtrl+C", [t] { t->copy(); });
    m.exec(pt);
}
} // namespace ctm
