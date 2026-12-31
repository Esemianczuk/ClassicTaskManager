#include "manager.h"
namespace ctm {
Panel::Panel(Manager* parent, S title) : Classic(parent, title), owner(parent) {
    setAttribute(Qt::WA_DeleteOnClose);
}
void Panel::query(Row operation, std::function<void(Row)> callback) {
    if (pending)
        return;
    pending = true;
    auto* job = new QFutureWatcher<Row>(this);
    connect(job, &QFutureWatcher<Row>::finished, this, [this, job, callback] {
        pending = false;
        job->deleteLater();
        if (isVisible())
            callback(job->result());
    });
    job->setFuture(QtConcurrent::run([operation] { return request(operation); }));
}
void Manager::panel(Panel* window) {
    panels.append(window);
    window->show();
    window->sample();
}
static void filter(Rows& data, S text) {
    if (text.isEmpty())
        return;
    data.removeIf([&](const Row& r) {
        for (const auto& val : r)
            if (str(val).contains(text, Qt::CaseInsensitive))
                return false;
        return true;
    });
}
class Temperatures final : public Panel {
    QGroupBox* box;
    Graph* plot;
    Table* list;
    QLabel* note;
    QHash<S, QPair<double, double>> extrema;
    int phase = 0;

  public:
    explicit Temperatures(Manager* m) : Panel(m, "Temperatures") {
        resize(726, 495);
        setMinimumSize(520, 320);
        plot = new Graph;
        box = frame("Temperature History", plot);
        content->addWidget(box, 2);
        list = new Table("Temperatures",
                         {{"name", "Sensor", 188, ""},
                          {"celsius", "Current", 83, "temperature"},
                          {"low", "Minimum", 82, "temperature"},
                          {"high", "Maximum", 83, "temperature"},
                          {"source", "Source", 150, ""}},
                         {"id"}, "name");
        list->horizontalHeader()->setStretchLastSection(true);
        list->changed = [this] {
            Row r = list->item();
            if (r.isEmpty())
                return;
            auto series = owner->perf->sensors.value(str(r["id"]));
            double limit = 10 * std::ceil(series.peak(180, 100) / 10);
            plot->showTrack(series, phase, limit);
            box->setTitle(escape(str(r["name"])) + "   0–" + unit(limit, " °C"));
            S age = r.contains("age") ? "   •   SMART sample " + str(r["age"]) + " s old" : S();
            note->setText("Minimum and maximum since opening this window." + age);
        };
        content->addWidget(list, 4);
        note = label();
        content->addWidget(note);
        auto* legend = new QLabel(
            "Color scale &nbsp; <b style='color:#006332'>Below 60 °C</b> &nbsp; <b "
            "style='color:#864600'>60–79 °C</b> &nbsp; <b style='color:#b31316'>80 °C and up</b>");
        legend->setToolTip("Display colors only. Each component has its own operating limits.");
        content->addWidget(legend);
        buttons("Close", "");
    }
    void sample() override {
        auto readings = rows(owner->snapshot["temperatures"]);
        if (readings.isEmpty()) {
            close();
            return;
        }
        phase++;
        auto old = std::move(extrema);
        extrema.clear();
        for (auto& r : readings) {
            S id = str(r["id"]);
            double t = num(r["celsius"]);
            auto range = old.value(id, {t, t});
            range.first = std::min(range.first, t);
            range.second = std::max(range.second, t);
            r["low"] = range.first;
            r["high"] = range.second;
            extrema[id] = range;
        }
        list->fill(readings);
        if (list->item().isEmpty())
            list->pick("id", readings.first()["id"]);
    }
};
void Manager::temperatures() {
    if (snapshot["temperatures"].toArray().isEmpty())
        return;
    for (auto& p : panels)
        if (auto* d = dynamic_cast<Temperatures*>(p.data())) {
            d->showNormal();
            d->raise();
            d->activateWindow();
            return;
        }
    panel(new Temperatures(this));
}
class Properties final : public Panel {
    Row original;
    QLabel* notice;
    QTabWidget* tabs;
    QLineEdit *path, *cwd;
    QPlainTextEdit* cmd;
    QHash<S, QLabel*> fields;
    Table* threads;
    Table* files;
    QHash<Table*, QLineEdit*> filters;
    QHash<Table*, QLabel*> notes;
    Row details;
    bool exited = false;
    QVBoxLayout* page(S name) {
        auto* w = new QWidget;
        tabs->addTab(w, name);
        return column(w, 8, 5);
    }
    void group(QVBoxLayout* page, S name, QList<QPair<S, S>> pairs) {
        auto* box = new QGroupBox(name);
        auto* g = new QGridLayout(box);
        g->setContentsMargins(10, 6, 10, 7);
        g->setVerticalSpacing(2);
        g->setHorizontalSpacing(12);
        int count = (pairs.size() + 1) / 2;
        for (int i = 0; i < pairs.size(); i++) {
            auto entry = pairs[i];
            auto* value = label("—");
            value->setAlignment(Qt::AlignRight | Qt::AlignVCenter);
            value->setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Preferred);
            value->setTextInteractionFlags(Qt::TextSelectableByMouse);
            fields.insert(entry.first, value);
            g->addWidget(label(entry.second), i % count, i / count * 2);
            g->addWidget(value, i % count, i / count * 2 + 1);
        }
        g->setColumnStretch(1, 1);
        g->setColumnStretch(3, 1);
        page->addWidget(box);
    }
    Table* list(S name, Cols cols, S sort, QStringList keys) {
        auto* tab = page(name);
        auto* search = field("Find " + name.remove('&').toLower() + "…");
        tab->addWidget(search);
        auto* table = new Table(name, cols, keys, sort, false, true);
        table->horizontalHeader()->setStretchLastSection(true);
        auto* count = label();
        tab->addWidget(table, 1);
        tab->addWidget(count);
        filters[table] = search;
        notes[table] = count;
        connect(search, &QLineEdit::textChanged, this, [this, table] { fill(table); });
        return table;
    }
    void fill(Table* table) {
        auto values = details[table == files ? "files" : "threads"];
        if (!values.isArray()) {
            table->fill({});
            const S reason = str(details[table == files ? "files_error" : "threads_error"]);
            notes.value(table)->setText(reason.isEmpty() ? "Details are unavailable for this process."
                                                         : reason);
            return;
        }
        auto data = rows(values);
        filter(data, filters.value(table)->text());
        table->fill(data);
        notes.value(table)->setText(S::number(data.size()) +
                                    (table == files ? " open descriptors" : " threads"));
    }
    void assign(S key, S text) {
        if (auto* field = fields.value(key)) {
            field->setText(text.isEmpty() ? "—" : text);
            field->setToolTip("<qt>" + text.toHtmlEscaped() + "</qt>");
        }
    }

  public:
    explicit Properties(Manager* m, const Row& r)
        : Panel(m, str(r["name"]) + " Properties"), original(r) {
        notice = label("This process has exited. The last sample is shown.");
        notice->hide();
        content->addWidget(notice);
        tabs = new QTabWidget;
        content->addWidget(tabs, 1);
        auto* general = page("&General");
        auto* image = new QGroupBox("Image");
        auto* grid = new QGridLayout(image);
        path = new QLineEdit;
        cwd = new QLineEdit;
        cmd = new QPlainTextEdit;
        path->setReadOnly(true);
        cwd->setReadOnly(true);
        cmd->setReadOnly(true);
        cmd->setFixedHeight(61);
        cmd->setToolTip("Recognized sensitive arguments and scripts are hidden.");
        grid->addWidget(label("Path"), 0, 0);
        grid->addWidget(path, 0, 1);
        grid->addWidget(label("Current folder"), 1, 0);
        grid->addWidget(cwd, 1, 1);
        grid->addWidget(label("Command line"), 2, 0, Qt::AlignTop);
        grid->addWidget(cmd, 2, 1);
        general->addWidget(image);
        group(general, "Process",
              {{"pid", "Process ID"},
               {"ppid", "Parent process ID"},
               {"user", "User name"},
               {"started", "Started"},
               {"status", "Status"},
               {"nice", "Nice level"},
               {"threads", "Threads"},
               {"fds", "File descriptors"}});
        group(general, "Activity",
              {{"cpu", "CPU usage"},
               {"time", "CPU time"},
               {"read_rate", "Read speed"},
               {"write_rate", "Write speed"},
               {"gpu", "GPU usage"},
               {"vram", "Video memory"},
               {"engine", "GPU engine"},
               {"session", "Session ID"}});
        general->addStretch();
        auto* mem = page("&Memory");
        group(mem, "Memory usage",
              {{"rss", "Working set"},
               {"peak", "Peak working set"},
               {"vms", "Virtual size"},
               {"faults", "Page faults"},
               {"read", "Total read"},
               {"write", "Total written"}});
        group(mem, "Memory mappings",
              {{"Private", "Private pages"},
               {"Shared", "Shared pages"},
               {"Private_Clean", "Private clean"},
               {"Private_Dirty", "Private dirty"},
               {"Shared_Clean", "Shared clean"},
               {"Shared_Dirty", "Shared dirty"},
               {"Anonymous", "Anonymous"},
               {"AnonHugePages", "Huge pages"},
               {"Pss", "Proportional set"},
               {"Pss_File", "File PSS"},
               {"Pss_Anon", "Anonymous PSS"},
               {"Pss_Shmem", "Shared PSS"},
               {"Swap", "Swap"},
               {"Locked", "Locked"}});
        group(mem, "Address space",
              {{"VmPeak", "Peak virtual size"},
               {"VmData", "Data"},
               {"VmStk", "Stack"},
               {"VmExe", "Executable"},
               {"VmLib", "Libraries"},
               {"VmPTE", "Page tables"}});
        mem->addWidget(label("Proportional set size (PSS) divides shared pages among their users."));
        mem->addStretch();
        threads = list("&Threads",
                       {{"tid", "Thread ID", 86, "id"},
                        {"name", "Name", 166, ""},
                        {"state", "Status", 105, ""},
                        {"cpu_time", "CPU Time", 92, "cpu_time"},
                        {"nice", "Nice", 58, "id"},
                        {"cpu", "Last CPU", 75, "id"}},
                       "tid", {"tid", "start"});
        files = list("&Open Files",
                     {{"fd", "FD", 63, "id"},
                      {"type", "Type", 119, ""},
                      {"target", "File or Object Name", 300, ""}},
                     "fd", {"fd", "target"});
#ifdef Q_OS_MACOS
        tabs->setTabVisible(2, false);
#elif defined(Q_OS_WIN)
        tabs->setTabVisible(3, false);
#endif
        buttons("Close", "");
        setMinimumSize(615, 495);
        resize(675, 527);
        connect(tabs, &QTabWidget::currentChanged, this, [this] {
            if (!exited)
                sample();
        });
    }
    void sample() override {
        Row r = owner->process(original);
        if (r.isEmpty()) {
            exited = true;
            notice->setText("This process has exited. The last sample is shown.");
            notice->show();
            return;
        }
        for (S k :
             {"pid", "ppid", "user", "status", "nice", "threads", "fds", "engine", "session", "faults"})
            assign(k, str(r[k]));
        for (S k : {"cpu", "gpu"})
            assign(k, format(r[k], "pct"));
        for (S k : {"rss", "peak", "vms", "read", "write", "vram"})
            assign(k, format(r[k], "size"));
        for (S k : {"read_rate", "write_rate"})
            assign(k, format(r[k], "rate"));
        assign("time", format(r["time"], "cpu_time"));
        assign("started", format(r["started"], "stamp"));
        static const QStringList sections{"general", "memory", "threads", "files"};
        const int page = tabs->currentIndex();
        Row op = target("details", r);
        op["section"] = sections.value(page);
        query(op, [this, page](Row response) {
            if (exited)
                return;
            if (tabs->currentIndex() != page) {
                // A user can change pages while the previous query is in flight.
                // Fetch the current page immediately, even if updates are paused.
                sample();
                return;
            }
            if (!response["ok"].toBool()) {
                notice->setText(str(response["error"]));
                notice->show();
                return;
            }
            notice->hide();
            details = response["data"].toObject();
            auto set = [](QLineEdit* e, S text) {
                if (e->text() != text) {
                    e->setText(text);
                    e->setCursorPosition(0);
                }
            };
            set(path, str(details["exe"]));
            set(cwd, str(details["cwd"]));
            if (cmd->toPlainText() != str(details["command"]))
                cmd->setPlainText(str(details["command"]));
            if (page == 1) {
                auto memory = details["memory"].toObject();
                for (auto it = fields.constBegin(); it != fields.constEnd(); ++it)
                    if (it.key().at(0).isUpper())
                        assign(it.key(), sizeText(num(memory[it.key()])));
            }
            if (page == 2)
                fill(threads);
            if (page == 3)
                fill(files);
        });
    }
};
void Manager::properties(Row row) {
    if (!process(row).isEmpty())
        panel(new Properties(this, row));
}

class Family final : public Panel {
    Row root;
    QTreeWidget* list;
    QLabel* note;
    QPushButton *go, *end;
    bool first = true;
    Row selected() const {
        auto* item = list->currentItem();
        if (!item || owner->process(root).isEmpty())
            return {};
        for (auto* p = item->parent(); p; p = p->parent())
            if (!p->isExpanded())
                return {};
        Row r = {{"pid", item->data(0, Qt::UserRole).toLongLong()},
                 {"start", item->data(0, Qt::UserRole + 1).toLongLong()}};
        return owner->process(r);
    }
    void updateButtons() {
        auto r = selected();
        go->setEnabled(!r.isEmpty());
        end->setEnabled(actionable(r));
    }
    using Key = QPair<qint64, qint64>;
    static Key key(QTreeWidgetItem* node) {
        return {node->data(0, Qt::UserRole).toLongLong(), node->data(0, Qt::UserRole + 1).toLongLong()};
    }

  public:
    Family(Manager* m, const Row& r) : Panel(m, "Process Tree"), root(r) {
        note = label();
        content->addWidget(note);
        list = new QTreeWidget;
        list->setHeaderLabels(
            {"Image Name", "PID", "CPU", "Mem Usage", "GPU", "GPU Memory", "User Name", "Status"});
        int i = 0;
        for (int w : {280, 72, 62, 102, 62, 99, 109, 95})
            list->setColumnWidth(i++, w);
        list->setExpandsOnDoubleClick(false);
        list->setContextMenuPolicy(Qt::CustomContextMenu);
        content->addWidget(list, 1);
        auto* h = horizontal();
        h->addWidget(button("E&xpand All", [this] { list->expandAll(); }));
        h->addWidget(button("&Collapse All", [this] { list->collapseAll(); }));
        h->addStretch();
        go = button("&Go To Process", [this] { owner->go(selected()); });
        end = button("&End Process Tree", [this] { owner->act(selected(), "kill_tree"); });
        h->addWidget(go);
        h->addWidget(end);
        h->addWidget(button("Close", [this] { close(); }));
        content->addLayout(h);
        connect(list, &QTreeWidget::itemDoubleClicked, this, [this] {
            if (!selected().isEmpty())
                owner->go(selected());
        });
        connect(list, &QTreeWidget::itemSelectionChanged, this, &Family::updateButtons);
        connect(list, &QTreeWidget::itemCollapsed, this, &Family::updateButtons);
        connect(list, &QTreeWidget::itemExpanded, this, &Family::updateButtons);
        connect(list, &QWidget::customContextMenuRequested, this, [this](QPoint p) {
            auto* item = list->itemAt(p);
            if (!item)
                return;
            list->setCurrentItem(item);
            owner->processMenu(selected(), list->viewport()->mapToGlobal(p));
        });
        setMinimumSize(635, 250);
        resize(938, 445);
        list->setFocus();
    }
    void sample() override {
        auto live = owner->process(root);
        if (live.isEmpty()) {
            note->setText("The selected process exited. The last tree is shown.");
            updateButtons();
            return;
        }
        auto target = list->currentItem() ? key(list->currentItem())
                                          : Key(root["pid"].toInteger(), root["start"].toInteger());
        int scroll = list->verticalScrollBar()->value();
        QSet<Key> collapsed;
        for (QTreeWidgetItemIterator it(list); *it; ++it)
            if ((*it)->childCount() && !(*it)->isExpanded())
                collapsed.insert(key(*it));
        QSignalBlocker lock(list);
        list->clear();
        auto& index = owner->index;
        QHash<qint64, QList<qint64>> children;
        for (auto it = index.constBegin(); it != index.constEnd(); ++it) {
            auto parent = it.value()["ppid"].toInteger();
            auto ancestor = index.value(parent);
            if (!ancestor.isEmpty() &&
                ancestor.value("start").toInteger() <= it.value()["start"].toInteger())
                children[parent].append(it.key());
        }
        auto* parent = list->invisibleRootItem();
        QSet<qint64> seen;
        QList<qint64> lineage;
        qint64 pid = live["pid"].toInteger();
        while (index.contains(pid) && !seen.contains(pid)) {
            seen.insert(pid);
            lineage.prepend(pid);
            auto p = index.value(pid)["ppid"].toInteger();
            if (!children.value(p).contains(pid))
                break;
            pid = p;
        }
        auto node = [&](qint64 pid, QTreeWidgetItem* parent) {
            auto r = index.value(pid);
            auto* item = new QTreeWidgetItem(parent, {str(r["name"]), str(r["pid"]),
                                                      format(r["cpu"], "pct"), format(r["rss"], "kb"),
                                                      format(r["gpu"], "pct"), format(r["vram"], "size"),
                                                      str(r["user"]), str(r["status"])});
            item->setData(0, Qt::UserRole, pid);
            item->setData(0, Qt::UserRole + 1, r["start"].toInteger());
            if (pid == root["pid"].toInteger()) {
                auto f = list->font();
                f.setBold(true);
                item->setFont(0, f);
            }
            item->setExpanded(!collapsed.contains(key(item)));
            if (target == key(item))
                list->setCurrentItem(item);
            return item;
        };
        for (auto id : lineage)
            parent = node(id, parent);
        QList<QPair<qint64, QTreeWidgetItem*>> queue{{root["pid"].toInteger(), parent}};
        int descendants = 0;
        while (!queue.isEmpty()) {
            auto next = queue.takeFirst();
            auto ids = children.value(next.first);
            std::sort(ids.begin(), ids.end());
            for (auto child : ids)
                if (!seen.contains(child)) {
                    seen.insert(child);
                    descendants++;
                    queue.append({child, node(child, next.second)});
                }
        }
        note->setText(str(root["name"]) + " (PID " + str(root["pid"]) + ")     " +
                      S::number(descendants) + " descendants");
        if (first && list->currentItem())
            list->scrollToItem(list->currentItem());
        else
            list->verticalScrollBar()->setValue(scroll);
        first = false;
        updateButtons();
    }
};
void Manager::tree(Row row) {
    if (!process(row).isEmpty())
        panel(new Family(this, row));
}
class Resources final : public Panel {
    QLineEdit* search;
    QLabel* note;
    Table *activity, *devices, *volumes, *adapters, *sockets;
    Table* selected = nullptr;
    QPushButton* go;
    Rows endpoints, mounts;
    QStringList errors;
    QElapsedTimer since;
    bool wasNetwork = false;
    void display(Table* t, Rows data) {
        filter(data, search->text());
        t->fill(data);
    }
    void render() {
        const auto& s = owner->snapshot;
        if (tabs->currentIndex()) {
            display(sockets, endpoints);
            display(adapters, rows(s["net"]));
        } else {
            auto procs = rows(s["processes"]);
            procs.removeIf(
                [](const Row& r) { return !r["read_rate"].toDouble() && !r["write_rate"].toDouble(); });
            for (auto& r : procs)
                r["total"] = r["read_rate"].toDouble() + r["write_rate"].toDouble();
            display(activity, procs);
            display(devices, rows(s["disks"]));
            display(volumes, mounts);
        }
        go->setEnabled(selected && selected->isVisible() && !owner->process(selected->item()).isEmpty());
    }
    void page(S name, QList<QPair<S, Table*>> sections) {
        auto* widget = new QWidget;
        auto* v = column(widget, 7, 5);
        for (auto pair : sections) {
            auto* table = pair.second;
            auto* area = frame(pair.first, table);
            v->addWidget(area, table == sockets ? 2 : 1);
            table->changed = [this, table] {
                if (table->hasFocus() || table->viewport()->hasFocus())
                    selected = table;
                go->setEnabled(selected && selected->isVisible() &&
                               !owner->process(selected->item()).isEmpty());
            };
            if (table == sockets || table == activity) {
                connect(table, &QTableView::doubleClicked, this, [this, table] {
                    if (!owner->process(table->item()).isEmpty())
                        owner->go(table->item());
                });
                table->menu = [this, table](Row row, QPoint pt) {
                    QMenu menu;
                    auto live = owner->process(row);
                    command(&menu, "Go To Process", [this, live] { owner->go(live); }, !live.isEmpty());
                    command(
                        &menu, "Properties", [this, live] { owner->properties(live); }, !live.isEmpty());
                    command(&menu, "Copy", [table] { table->copy(); });
                    menu.exec(pt);
                };
            }
        }
        tabs->addTab(widget, name);
    }

  public:
    QTabWidget* tabs;
    explicit Resources(Manager* m) : Panel(m, "Resource Monitor") {
        setMinimumSize(600, 420);
        resize(810, 560);
        tabs = new QTabWidget;
        content->addWidget(tabs, 1);
        activity = new Table("Processes with Disk I/O",
                             {{"name", "Image", 145, ""},
                              {"pid", "PID", 69, "id"},
                              {"read_rate", "Read (B/sec)", 105, "number"},
                              {"write_rate", "Write (B/sec)", 103, "number"},
                              {"total", "Total (B/sec)", 112, "number"},
                              {"read", "Read", 92, "size"},
                              {"write", "Written", 90, "size"}},
                             {"pid", "start"}, "total", true);
        devices = new Table("Physical Disks",
                            {{"name", "Disk", 80, ""},
                             {"read_rate", "Read (B/sec)", 110, "number"},
                             {"write_rate", "Write (B/sec)", 104, "number"},
                             {"reads", "Reads/sec", 86, "number"},
                             {"writes", "Writes/sec", 86, "number"},
                             {"busy", "Active", 74, "pct"},
                             {"read", "Read", 90, "size"},
                             {"write", "Written", 86, "size"}},
                            {"name"}, "name");
        volumes = new Table("Local Volumes",
                            {{"mount", "Mount Point", 235, ""},
                             {"device", "Device", 115, ""},
                             {"fs", "File System", 92, ""},
                             {"total", "Capacity", 100, "size"},
                             {"free", "Available", 100, "size"},
                             {"percent", "Used", 70, "pct"}},
                            {"mount", "device"}, "mount");
        adapters = new Table("Network Adapters",
                             {{"name", "Adapter", 125, ""},
                              {"ip", "IPv4 Address", 147, ""},
                              {"rx", "Receive (B/sec)", 120, "number"},
                              {"tx", "Send (B/sec)", 110, "number"},
                              {"errors", "Errors", 60, "number"},
                              {"drops", "Dropped", 70, "number"},
                              {"status", "Status", 86, ""}},
                             {"name"}, "rx", true);
        sockets = new Table("TCP and UDP Endpoints",
                            {{"name", "Image", 122, ""},
                             {"pid", "PID", 66, "id"},
                             {"protocol", "Protocol", 69, ""},
                             {"local", "Local Address", 174, ""},
                             {"remote", "Remote Address", 178, ""},
                             {"status", "State", 103, ""}},
                            {"pid", "start", "protocol", "local", "remote"}, "name");
        auto* bottom = horizontal();
        search = field("Filter measurements");
        bottom->addWidget(label("Find"));
        bottom->addWidget(search);
        note = label();
        note->setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Preferred);
        bottom->addWidget(note, 1);
        go = button("&Go To Process", [this] {
            if (selected)
                owner->go(selected->item());
        });
        bottom->addWidget(go);
        go->setEnabled(false);
        bottom->addWidget(button("Close", [this] { close(); }));
        content->addLayout(bottom);
        page("&Disk", {{activity->name, activity}, {devices->name, devices}, {volumes->name, volumes}});
        page("&Network", {{sockets->name, sockets}, {adapters->name, adapters}});
        new QShortcut(QKeySequence::Find, this, [this] {
            search->setFocus();
            search->selectAll();
        });
        connect(search, &QLineEdit::textChanged, this, &Resources::render);
        connect(tabs, &QTabWidget::currentChanged, this, [this] {
            selected = nullptr;
            sample();
        });
    }
    void sample() override {
        bool network = tabs->currentIndex() == 1;
        render();
        if (pending ||
            (since.isValid() && network == wasNetwork && since.elapsed() < (network ? 900 : 4000)))
            return;
        wasNetwork = network;
        since.start();
        query({{"op", network ? "connections" : "volumes"}}, [this, network](Row result) {
            (network ? endpoints : mounts) = rows(result["data"]);
            if ((tabs->currentIndex() == 1) != network) {
                sample();
                return;
            }
            S text = result["ok"].toBool() ? (network ? "Some socket owners may be hidden." : "")
                                           : str(result["error"]);
            note->setText(text);
            note->setToolTip(text.toHtmlEscaped());
            render();
        });
    }
};
void Manager::resources(bool network) {
    for (auto& p : panels)
        if (auto* d = dynamic_cast<Resources*>(p.data())) {
            if (network)
                d->tabs->setCurrentIndex(1);
            d->showNormal();
            d->raise();
            d->activateWindow();
            return;
        }
    auto* res = new Resources(this);
    if (network)
        res->tabs->setCurrentIndex(1);
    panel(res);
}
} // namespace ctm
