#include "manager.h"
#include "columns.h"

namespace ctm {
static constexpr auto lime = "#00ff00";
static constexpr auto yellow = "#ffff00";
double Track::peak(int count, double minimum) const {
    for (auto it = points.rbegin(); it != points.rend() && count-- > 0; ++it)
        for (auto v : *it)
            if (std::isfinite(v))
                minimum = std::max(v, minimum);
    return minimum;
}
Graph::Graph() {
    setMinimumSize(48, 39);
    setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Expanding);
}
void Graph::add(double a, double b, double c) {
    series.push(a, b, c);
    phase++;
    update();
}
void Graph::showTrack(const Track& track, int time, double scale) {
    series = track;
    phase = time;
    limit = scale;
    update();
}
void Graph::paintEvent(QPaintEvent*) {
    QPainter p(this);
    bevel(p, rect(), QColor("#808080"), Qt::white);
    auto r = rect().adjusted(1, 1, -1, -1);
    p.fillRect(r, Qt::black);
    p.setClipRect(r);
    int count = std::clamp(r.width() / 4, 28, 110);
    double step = (r.width() - 1.0) / (count - 1);
    QColor dark("#008000");
    // Fractional device pixels get proportional coverage throughout the grid.
    p.setRenderHint(QPainter::Antialiasing, devicePixelRatioF() != std::floor(devicePixelRatioF()));
    for (int y = r.bottom() - 9; y > 0; y -= 10)
        p.fillRect(1, y, r.width(), 1, dark);
    for (int x = r.right() - qRound(phase * step) % 10; x > 0; x -= 10)
        p.fillRect(x, 1, 1, r.height(), dark);
    // Coordinates stay in DIPs. Snap the sampling baseline to a device pixel
    // centre, preserving fractional values for the trace, even between displays.
    p.setRenderHint(QPainter::Antialiasing);
    const double dpr = devicePixelRatioF();
    auto snap = [dpr](double n) { return (std::round(n * dpr) + dpr / 2.) / dpr; };
    for (int k = 0; k < channels; k++) {
        p.setPen(QPen(k == 0   ? QColor(lime)
                      : k == 1 ? second
                               : QColor(yellow),
                      1.0, Qt::SolidLine, Qt::RoundCap, Qt::RoundJoin));
        QPolygonF path;
        auto flush = [&] {
            if (path.size() == 1)
                p.drawPoint(path.first());
            else if (!path.isEmpty())
                p.drawPolyline(path);
            path.clear();
        };
        int j = 0;
        for (auto it = series.points.rbegin(); it != series.points.rend() && j < count; ++it, ++j) {
            double val = (*it)[k];
            if (!std::isfinite(val)) {
                flush();
                continue;
            }
            double height = std::clamp(val / limit, 0., 1.) * (r.height() - 1);
            path.append({snap(r.right()) - j * step, snap(r.bottom()) - height});
        }
        flush();
    }
}
Meter::Meter() {
    setMinimumSize(62, 62);
    setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Expanding);
}
void Meter::set(double v, S s, double k) {
    value = v;
    text = s;
    kernel = k;
    update();
}
void Meter::paintEvent(QPaintEvent*) {
    QPainter p(this);
    bevel(p, rect(), QColor("#808080"), Qt::white);
    p.fillRect(rect().adjusted(1, 1, -1, -1), Qt::black);
    int n = std::max(2, (height() - 32) / 4), bar = std::min(19, (width() - 16) / 2);
    for (int i = 0; i < n; i++) {
        auto c = QColor(i < std::round(kernel * n / 100)  ? "#ff2222"
                        : i < std::round(value * n / 100) ? lime
                                                          : "#004000");
        for (int x : {width() / 2 - 1 - bar, width() / 2 + 1})
            p.fillRect(x, height() - 26 - i * 4, bar, 3, c);
    }
    p.setPen(QColor(lime));
    p.drawText(QRect(1, height() - 22, width() - 2, 20), Qt::AlignCenter, text);
}
Stats::Stats(S title, QStringList keys) : QGroupBox(title) {
    auto* g = new QGridLayout(this);
    g->setContentsMargins(11, 6, 11, 7);
    g->setSpacing(1);
    for (const S& k : keys) {
        int i = fields.size();
        captions << label(k);
        g->addWidget(captions.last(), i, 0);
        auto* l = label("—");
        l->setTextInteractionFlags(Qt::TextSelectableByMouse);
        l->setAlignment(Qt::AlignRight | Qt::AlignVCenter);
        g->addWidget(l, i, 1);
        fields << l;
    }
    g->setColumnStretch(1, 1);
}
void Stats::set(QStringList values) {
    bool any = false;
    for (int i = 0; i < fields.size(); i++) {
        auto v = values.value(i);
        const bool has = !v.isEmpty() && v != "—";
        fields[i]->setText(v);
        fields[i]->setVisible(has);
        captions[i]->setVisible(has);
        any |= has;
    }
    setVisible(any);
}
static double sum(const Rows& data, S key) {
    double n = 0;
    bool have = false;
    for (const Row& r : data)
        if (r[key].isDouble()) {
            have = true;
            n += num(r[key]);
        }
    return have ? n : NAN;
}
static S rate(double n) {
    return std::isfinite(n) ? sizeText(n) + "/s" : "—";
}
static double ratio(double a, double b) {
    return b > 0 ? 100 * a / b : NAN;
}
static QLabel* shrinking(bool rich = false) {
    auto* l = label();
    l->setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Preferred);
    if (rich)
        l->setTextFormat(Qt::RichText);
    return l;
}
Performance::Performance(Manager* m) {
    auto* v = column(this, 9, 5);
    processor = new QWidget;
    auto* bar = horizontal(processor);
    model = shrinking();
    model->installEventFilter(this);
    speed = label();
    bar->addWidget(model, 1);
    bar->addWidget(speed);
    v->addWidget(processor);
    thermal = new QWidget;
    auto* strip = horizontal(thermal);
    temps = shrinking(true);
    temps->installEventFilter(this);
    strip->addWidget(temps, 1);
    strip->addWidget(button("&Temperatures...", [m] { m->temperatures(); }));
    v->addWidget(thermal);
    thermal->hide();
    charts = new QWidget;
    auto* plots = new QGridLayout(charts);
    plots->setContentsMargins(0, 0, 0, 0);
    plots->setVerticalSpacing(4);
    plots->setHorizontalSpacing(10);
    cpu = new Meter;
    memory = new Meter;
    memHistory = new Graph;
    all = new Graph;
    auto* history = new QWidget;
    grid = new QGridLayout(history);
    grid->setContentsMargins(0, 0, 0, 0);
    grid->setSpacing(2);
    grid->addWidget(all, 0, 0);
    cpuBox = frame("CPU Usage History", history);
    memoryBox = frame("Physical Memory Usage History", memHistory);
    plots->addWidget(frame("CPU Usage", cpu), 0, 0);
    plots->addWidget(cpuBox, 0, 1);
    plots->addWidget(frame("Mem Usage", memory), 1, 0);
    plots->addWidget(memoryBox, 1, 1);
    plots->setColumnMinimumWidth(0, 91);
    plots->setColumnStretch(1, 1);
    plots->setRowStretch(0, 5);
    plots->setRowStretch(1, 4);
    v->addWidget(charts, 1);
    details = new QWidget;
    auto* cols = horizontal(details, 0, 10);
    auto* left = column(nullptr, 0, 5);
    auto* mid = column(nullptr, 0, 5);
    auto* right = column(nullptr, 0, 5);
    totals = new Stats("Totals", {"Handles", "Threads", "Processes"});
    commit = new Stats("Commit Charge (MB)", {"Total", "Limit", "Swap in use"});
    physical = new Stats("Physical Memory (MB)", {"Total", "Available", "System Cache"});
    slab = new Stats("Kernel Memory (MB)", {"Slab", "Reclaimable", "Nonreclaimable"});
    system = new Stats("System", {"Up Time", "Processors", "I/O Read", "I/O Write"});
    left->addWidget(totals);
    left->addWidget(commit);
    mid->addWidget(physical);
    mid->addWidget(slab);
    right->addWidget(system, 1);
    right->addWidget(button("&Resource Monitor...", [m] { m->resources(); }));
    for (auto* c : {left, mid, right})
        cols->addLayout(c, 1);
    v->addWidget(details);
}
void Performance::present() {
    auto* v = static_cast<QVBoxLayout*>(layout());
    v->addWidget(processor);
    v->addWidget(thermal);
    v->addWidget(charts, 1);
    v->addWidget(details);
    charts->show();
    refreshTemps(false);
}
void Performance::arrange(bool merged, bool columns) {
    joined = merged;
    side = columns;
    cpuBox->setTitle(side ? "CPU History" : "CPU Usage History");
    memoryBox->setTitle(side ? "Memory History" : "Physical Memory Usage History");
    for (auto* m : {cpu, memory})
        m->setMinimumHeight(joined ? 44 : 62);
    for (auto* g : {all, memHistory})
        g->setMinimumHeight(joined ? 25 : 39);
    for (auto* g : cores)
        g->setMinimumSize(joined ? QSize(8, 8) : QSize(15, 15));
    rebuild();
}
void Performance::compact(bool small) {
    processor->setVisible(!small);
    details->setVisible(!small);
    thermal->setVisible(!small && !sensors.isEmpty());
    cpuBox->setTitle((small || side) ? "CPU History" : "CPU Usage History");
    memoryBox->setTitle((small || side) ? "Memory History" : "Physical Memory Usage History");
}
void Performance::toggle(bool perCore, bool showKernel) {
    logical = perCore;
    kernel = showKernel;
    all->channels = kernel ? 2 : 1;
    all->update();
    for (auto* g : cores) {
        g->channels = all->channels;
        g->update();
    }
    rebuild();
}
void Performance::rebuild() {
    while (grid->count()) {
        auto* item = grid->takeAt(0);
        item->widget()->hide();
        delete item;
    }
    if (!logical || cores.isEmpty()) {
        grid->addWidget(all, 0, 0);
        all->show();
        return;
    }
    int n = cores.size(), cols = std::ceil(std::sqrt(n * (side ? 1 : 2)));
    for (int i = cols; i < cols + 6; i++)
        if (n % i == 0) {
            cols = i;
            break;
        }
    for (int i = 0; i < n; i++) {
        grid->addWidget(cores[i], i / cols, i % cols);
        cores[i]->show();
    }
}
void Performance::sample(const Row& s, bool small) {
    Array values = s["cpu"].toArray(), numbers = s["cpu_ids"].toArray(),
          clocks = s["ghz"].toArray();
    if (numbers != ids) {
        ids = numbers;
        for (auto* g : cores)
            delete g;
        cores.clear();
        for (int i = 0; i < ids.size(); i++) {
            auto* g = new Graph;
            g->setParent(grid->parentWidget());
            g->hide();
            g->setMinimumSize(joined ? QSize(8, 8) : QSize(15, 15));
            g->channels = kernel ? 2 : 1;
            cores.append(g);
        }
        rebuild();
    }
    double avg = 0, fast = 0;
    int count = 0;
    for (int i = 0; i < values.size() && i <= cores.size(); i++) {
        auto point = values.at(i).toArray();
        double v = num(point.at(0)), k = num(point.at(1));
        auto* g = i ? cores[i - 1] : all;
        g->add(v, k);
        S tip = (i ? "CPU " + str(ids.at(i - 1)) : S("All processors")) + "   " + pct(v);
        if (std::isfinite(k))
            tip += "    Kernel   " + pct(k);
        if (i) {
            auto hz = num(clocks.at(i - 1));
            if (std::isfinite(hz)) {
                count++;
                avg += hz;
                fast = std::max(fast, hz);
#if defined(Q_OS_MACOS) || defined(Q_OS_WIN)
                tip += "    Reported frequency  " + unit(hz, " GHz", 2);
#else
                tip += "    " + unit(hz, " GHz", 2);
#endif
            }
        } else
            cpu->set(v, pct(v), kernel ? k : NAN);
        g->setToolTip(tip);
    }
    model->setToolTip(str(s["cpu_model"]));
    model->setText(
        model->fontMetrics().elidedText(model->toolTip(), Qt::ElideRight, model->width()));
    cpu->setToolTip(model->toolTip());
#if defined(Q_OS_MACOS) || defined(Q_OS_WIN)
    // OS-reported frequency can be a fixed hardware value shared by all cores.
    speed->setText(S::number(ids.size()) + " logical CPUs" +
                   (count ? "     Reported frequency  " + unit(avg / count, " GHz", 2) : S()));
#else
    speed->setText(S::number(ids.size()) + " logical CPUs" +
                   (count ? "     Average  " + unit(avg / count, " GHz", 2) + "     Fastest  " +
                                unit(fast, " GHz", 2)
                          : S()));
#endif
    QStringList tips;
    bestTemps.clear();
    QSet<S> active;
    for (const auto& r : rows(s["temperatures"])) {
        S id = str(r["id"]), name = str(r["name"]), kind = str(r["kind"]);
        double temp = num(r["celsius"]);
        if (!std::isfinite(temp))
            continue;
        active.insert(id);
        sensors[id].push(temp);
        tips << name.toHtmlEscaped() + "  " + temperature(temp);
        auto rank = [](const Row& r) {
            static const QRegularExpression package("Tctl|Package|Tdie",
                                                    QRegularExpression::CaseInsensitiveOption);
            return num(r["celsius"]) + (str(r["name"]).contains(package) ? 500 : 0);
        };
        if (!bestTemps.contains(kind) || rank(r) > rank(bestTemps[kind]))
            bestTemps[kind] = r;
    }
    sensors.removeIf([&](auto it) { return !active.contains(it.key()); });
    if (!joined)
        refreshTemps(false);
    thermal->setToolTip("<qt>" + tips.join("<br>") + "</qt>");
    thermal->setVisible(!small && !tips.isEmpty());
    auto mem = s["mem"].toObject();
    double used = num(mem["InUse"]), total = num(mem["MemTotal"]), p = ratio(used, total);
    memory->set(p, sizeText(used));
    memory->setToolTip(sizeText(used) + " / " + sizeText(total));
    memHistory->add(p);
    auto processes = rows(s["processes"]);
    totals->set(
        {format(s["handles"]), unit(sum(processes, "threads")), S::number(processes.size())});
    auto mb = [&](QStringList keys) {
        QStringList out;
        for (auto k : keys)
            out << unit(std::floor(num(mem[k]) / 1048576));
        return out;
    };
    physical->set(mb({"MemTotal", "MemAvailable", "Cache"}));
    const bool haveCommit = mem["Committed_AS"].isDouble() && mem["CommitLimit"].isDouble();
    commit->setTitle(haveCommit ? "Commit Charge (MB)" : "Swap (MB)");
    commit->set(haveCommit ? mb({"Committed_AS", "CommitLimit", "SwapUsed"})
                           : mb({"SwapTotal", "", "SwapUsed"}));
    slab->set(mb({"Slab", "SReclaimable", "SUnreclaim"}));
    qint64 seconds = qint64(s["uptime"].toDouble());
    auto disks = rows(s["disks"]);
    system->set({S::number(seconds / 86400) + ":" +
                     format(seconds % 86400, "cpu_time").rightJustified(8, '0'),
                 S::number(ids.size()), rate(sum(disks, "read_rate")),
                 rate(sum(disks, "write_rate"))});
}
bool Performance::eventFilter(QObject* obj, QEvent* e) {
    if (e->type() == QEvent::Resize) {
        if (obj == model)
            model->setText(
                model->fontMetrics().elidedText(model->toolTip(), Qt::ElideRight, model->width()));
        else if (obj == temps)
            refreshTemps(omitGpu);
    }
    return QWidget::eventFilter(obj, e);
}
void Performance::refreshTemps(bool skipGpu) {
    omitGpu = skipGpu;
    QStringList labels;
    int space = temps->width();
    for (S kind : {"cpu", "gpu", "memory", "drive", "network", "board", "other"}) {
        // Keep every channel in the history dialog, including the selected GPU.
        if (!bestTemps.contains(kind) || (skipGpu && kind == "gpu"))
            continue;
        const Row& r = bestTemps[kind];
        const S reading = unit(num(r["celsius"]), " °C");
        auto name = str(r["name"]);
        int available = space - temps->fontMetrics().horizontalAdvance(reading) - 18;
        if (available < 26)
            break;
        name = temps->fontMetrics().elidedText(name, Qt::ElideRight, available);
        labels << name.toHtmlEscaped() + "&nbsp; " + temperature(num(r["celsius"]));
        space = available - temps->fontMetrics().horizontalAdvance(name) - 16;
        if (labels.size() == 2)
            break;
    }
    temps->setText(labels.join(" &nbsp; &nbsp; "));
}
Networking::Networking(Manager* m) {
    auto* v = column(this, 5, 0);
    tabs = new Tabs;
    v->addWidget(tabs);
    auto* a = new QWidget;
    auto* b = new QWidget;
    tabs->addTab(a, "Applications");
    tabs->addTab(b, "Adapters");
    auto* first = column(a, 7, 5);
    auto* last = column(b);
    auto setup = [](QGroupBox* box, Graph*& graph, QLabel*& caption) {
        auto* layout = column(box, 0, 4);
        layout->setContentsMargins(8, 5, 8, 6);
        graph = new Graph;
        graph->channels = 3;
        layout->addWidget(graph, 1);
        caption = shrinking();
        layout->addWidget(caption);
    };
    appBox = new QGroupBox("TCP Activity");
    setup(appBox, appChart, appCaption);
    appChart->setToolTip(
        "Live TCP rates use two readings per socket. UDP reports socket counts only.");
    first->addWidget(appBox, 4);
    auto* controls = horizontal();
    search = field("Application, user or PID");
    auto* find = new QLabel("&Find");
    find->setBuddy(search);
    controls->addWidget(find);
    controls->addWidget(search, 1);
    local = new QCheckBox("Include &local traffic");
    local->setChecked(m->prefs.value("networkLocal", true).toBool());
    controls->addWidget(local);
    controls->addStretch();
    reset = button("All Applications", [this] {
        search->clear();
        apps->clearSelection();
    });
    controls->addWidget(reset);
    first->addLayout(controls);
    apps = new Table("Network Applications", A_NET_COLUMNS, {"pid", "start"}, "total", true);
    apps->horizontalHeader()->setStretchLastSection(true);
    first->addWidget(apps, 6);
    auto* bottom = horizontal();
    note = shrinking();
    bottom->addWidget(note, 1);
    go = button("&Go To Process", [m, this] { m->go(apps->item()); });
    bottom->addWidget(go);
    bottom->addWidget(button("&Connections...", [m] { m->resources(true); }));
    first->addLayout(bottom);
    adapterBox = new QGroupBox("Network Utilization");
    setup(adapterBox, adapterChart, adapterCaption);
    last->addWidget(adapterBox, 2);
    adapters = new Table("Networking", N_COLUMNS, {"name"}, "name");
    last->addWidget(adapters, 1);
    virt = new QCheckBox("Show &virtual adapters");
    virt->setChecked(m->prefs.value("virtual", false).toBool());
    last->addWidget(virt);
    connect(virt, &QCheckBox::toggled, this, &Networking::filterAdapters);
    connect(local, &QCheckBox::toggled, this, &Networking::filter);
    connect(search, &QLineEdit::textChanged, this, &Networking::filter);
    connect(search, &QLineEdit::returnPressed, this, [this] {
        if (apps->modelData->rowCount()) {
            apps->selectRow(0);
            apps->setFocus();
        }
    });
    connect(apps, &QTableView::doubleClicked, this,
            [this, m] { m->properties(m->process(apps->item())); });
    apps->changed = [this] { redraw(false); };
    adapters->changed = [this] { redraw(true); };
    filter();
}
static S networkKey(bool local, const Row& row) {
    return S(local ? "all/" : "external/") +
           (row.isEmpty() ? S("*") : str(row["pid"]) + "/" + str(row["start"]));
}
void Networking::sample(const Row& s) {
    phase++;
    all = rows(s["net_apps"]);
    external = rows(s["net_external"]);
    devices = rows(s["net"]);
    QSet<S> active;
    auto push = [&](S key, double total, double tx, double rx) {
        active.insert(key);
        plots[key].push(total, tx, rx);
    };
    for (bool include : {true, false}) {
        const auto& data = include ? all : external;
        for (const Row& r : data)
            push(networkKey(include, r), num(r["total"]), num(r["tx"]), num(r["rx"]));
        push(networkKey(include, {}), sum(data, "total"), sum(data, "tx"), sum(data, "rx"));
    }
    for (const Row& r : devices) {
        double tx = num(r["tx"]), rx = num(r["rx"]);
        push("adapter/" + str(r["name"]), tx + rx, tx, rx);
    }
    plots.removeIf([&](auto it) { return !active.contains(it.key()); });
    S warning = s["net_warning"].toString();
    if (warning.isEmpty())
        warning = "TCP rates   •   UDP socket counts";
    note->setText(warning);
    note->setToolTip(warning + "\nTraffic with no verified owner is listed as Unattributed.");
    filter();
    filterAdapters();
}
void Networking::filter() {
    auto data = local->isChecked() ? all : external;
    S q = search->text().trimmed();
    if (!q.isEmpty())
        data.removeIf([&](const Row& r) {
            return !(str(r["name"]) + " " + str(r["pid"]) + " " + str(r["user"]))
                        .contains(q, Qt::CaseInsensitive);
        });
    apps->fill(data);
}
void Networking::filterAdapters() {
    auto data = devices;
    if (!virt->isChecked())
        data.removeIf([](const Row& r) { return !r["physical"].toBool(); });
    if (data.isEmpty())
        data = devices;
    adapters->fill(data);
    if (adapters->item().isEmpty() && !data.isEmpty()) {
        auto score = [](const Row& r) {
            return (r["status"] == "Connected" ? 1e15 : 0) + r["tx"].toDouble() +
                   r["rx"].toDouble();
        };
        auto best = std::max_element(data.begin(), data.end(), [&](const Row& a, const Row& b) {
            return score(a) < score(b);
        });
        adapters->pick("name", best->value("name"));
    }
}
void Networking::redraw(bool adapter) {
    auto r = (adapter ? adapters : apps)->item();
    S name = str(r["name"]);
    if (!adapter) {
        go->setEnabled(!missing(r["start"]));
        reset->setEnabled(!r.isEmpty() || !search->text().isEmpty());
        appBox->setTitle("TCP Activity   " +
                         (r.isEmpty() ? S("All Applications") : escape(name.left(48))));
    } else
        adapterBox->setTitle(r.isEmpty() ? "Network Utilization"
                                         : escape(name + "   " + str(r["ip"])));
    auto series = plots.value(adapter ? "adapter/" + name : networkKey(local->isChecked(), r));
    double top = series.peak(), power = std::pow(10, std::floor(std::log10(top))),
           scale = std::ceil(top / power) * power;
    (adapter ? adapterChart : appChart)->showTrack(series, phase, scale);
    auto point = series.points.empty() ? Point{NAN, NAN, NAN} : series.points.back();
    (adapter ? adapterCaption : appCaption)
        ->setText("Scale   " + rate(scale) + "     Total (green)   " + rate(point[0]) +
                  "     Sent (red)   " + rate(point[1]) + "     Received (yellow)   " +
                  rate(point[2]));
}
Graphics::Graphics(Manager* m) {
    auto* layout = column(this, 8, 5);
    header = new QWidget;
    auto* top = horizontal(header);
    device = new QComboBox;
    device->setMinimumWidth(260);
    info = shrinking(true);
    info->installEventFilter(this);
    info->setAlignment(Qt::AlignRight | Qt::AlignVCenter);
    top->addWidget(device);
    top->addWidget(info, 1);
    layout->addWidget(header);
    error = label();
    error->setWordWrap(true);
    error->hide();
    layout->addWidget(error);
    charts = new QWidget;
    grid = new QGridLayout(charts);
    grid->setContentsMargins(0, 0, 0, 0);
    grid->setHorizontalSpacing(7);
    grid->setVerticalSpacing(3);
    meter = new Meter;
    meter->setMinimumWidth(68);
    meterFrame = frame("GPU Usage", meter);
    grid->addWidget(meterFrame, 0, 0, 2, 1);
    for (int i = 0; i < 4; i++) {
        graphs[i] = new Graph;
        boxes[i] = frame("", graphs[i]);
        grid->addWidget(boxes[i], i / 2, 1 + i % 2);
    }
    graphs[0]->channels = 2;
    graphs[0]->second = QColor(yellow);
    graphs[0]->setToolTip("GPU utilization in green, memory controller activity in yellow.");
    grid->setColumnStretch(1, 1);
    grid->setColumnStretch(2, 1);
    layout->addWidget(charts, 5);
    clients = new QWidget;
    layout->addWidget(clients, 6);
    auto* lower = column(clients, 0, 5);
    summary = shrinking();
    summary->setTextInteractionFlags(Qt::TextSelectableByMouse);
    lower->addWidget(summary);
    table = new Table("GPU", G_COLUMNS, {"pid", "start"}, "vram", true);
    lower->addWidget(table, 1);
    commandStrip = new QWidget;
    auto* bottom = horizontal(commandStrip);
    auto* go = button("&Go To Process", [this, m] { m->go(table->item()); });
    bottom->addWidget(go);
    bottom->addStretch();
    auto* tree = button("End Process &Tree", [this, m] { m->act(table->item(), "kill_tree"); });
    auto* kill = button("&End Process", [this, m] { m->act(table->item(), "kill"); });
    bottom->addWidget(tree);
    bottom->addWidget(kill);
    lower->addWidget(commandStrip);
    table->changed = [this, go, tree, kill] {
        auto r = table->item();
        go->setEnabled(!missing(r["start"]));
        tree->setEnabled(actionable(r));
        kill->setEnabled(actionable(r));
    };
    table->changed();
    connect(table, &QTableView::doubleClicked, this, [this, m] { m->properties(table->item()); });
    connect(device, &QComboBox::currentIndexChanged, this, &Graphics::redraw);
}
void Graphics::present() {
    auto* v = static_cast<QVBoxLayout*>(layout());
    v->addWidget(header);
    v->addWidget(error);
    v->addWidget(charts, 5);
    v->addWidget(clients, 6);
    clients->show();
    arrange(false, false);
}
bool Graphics::showsTemperature() const {
    int i = device->currentIndex();
    return i >= 0 && i < gpus.size() && std::isfinite(num(gpus[i]["temp"]));
}
void Graphics::arrange(bool merged, bool columns) {
    joined = merged;
    side = columns;
    // A narrow pane gets two full-width histories above the video engines.
    meter->setMinimumHeight(joined ? 44 : 62);
    grid->removeWidget(meterFrame);
    grid->addWidget(meterFrame, 0, 0, side ? 3 : 2, 1);
    grid->setColumnMinimumWidth(0, joined ? 91 : 0);
    for (int k = 0; k < 4; k++) {
        graphs[k]->setMinimumHeight(joined ? 25 : 39);
        grid->removeWidget(boxes[k]);
        if (side && k < 2)
            grid->addWidget(boxes[k], k, 1, 1, 2);
        else
            grid->addWidget(boxes[k], side ? 2 : k / 2, 1 + k % 2);
    }
    redraw();
}
static S gpuKey(const Row& d) {
    return d["uuid"].toString().isEmpty() ? "device-" + str(d["index"]) : d["uuid"].toString();
}
void Graphics::sample(const Row& s, const Index& map) {
    phase++;
    index = map;
    gpus = rows(s["gpus"]);
    auto warning = s["gpu_error"].toString();
    if (gpus.isEmpty() && warning.isEmpty())
        warning = "No supported GPU counters available.";
    error->setText(warning);
    error->setVisible(!warning.isEmpty());
    QSignalBlocker block(device);
    QSet<S> active;
    int i = 0;
    for (const Row& d : gpus) {
        S id = gpuKey(d), name = "GPU " + str(d["index"]) + "   " + str(d["name"]);
        if (i >= device->count())
            device->addItem(name, id);
        else {
            device->setItemText(i, name);
            device->setItemData(i, id);
        }
        active.insert(id);
        auto& h = hist[id];
        h[0].push(num(d["gpu"]), num(d["memory"]));
        // Keep byte history where GPU memory is shared with the system.
        // A graph scale does not imply a dedicated VRAM capacity.
        h[1].push(d["shared_memory"].toBool() || !(num(d["total"]) > 0)
                      ? num(d["used"])
                      : ratio(num(d["used"]), num(d["total"])));
        h[2].push(num(d["encoder"]));
        h[3].push(num(d["decoder"]));
        i++;
    }
    while (device->count() > i)
        device->removeItem(i);
    hist.removeIf([&](auto it) { return !active.contains(it.key()); });
    if (i)
        device->setCurrentIndex(std::max(0, device->findData(current)));
    redraw();
}
bool Graphics::eventFilter(QObject* obj, QEvent* event) {
    if (obj == info && event->type() == QEvent::Resize)
        badges();
    return QWidget::eventFilter(obj, event);
}
void Graphics::badges() {
    const int i = device->currentIndex();
    if (i < 0 || i >= gpus.size())
        return;
    const auto& d = gpus.at(i);
    QStringList badges;
    if (joined && d["core_clock"].isDouble() && info->width() >= 395 && clients->isHidden())
        badges << "Core  " + unit(num(d["core_clock"]), " MHz");
    S t = temperature(num(d["temp"]));
    if (!t.isEmpty())
        badges << t;
    if (d["fan"].isDouble())
        badges << "Fan  " + pct(num(d["fan"]));
    if (d["watts"].isDouble()) {
        auto power = "Power  " + unit(num(d["watts"]), " W");
        if (d["limit"].isDouble())
            power += " / " + unit(num(d["limit"]), " W");
        badges << power;
    }
    info->setText(badges.join(" &nbsp; &nbsp; "));
}
void Graphics::redraw() {
    int i = device->currentIndex();
    device->setVisible(i >= 0 && i < gpus.size());
    if (i < 0 || i >= gpus.size()) {
        header->hide();
        charts->hide();
        table->hide();
        commandStrip->hide();
        meterFrame->hide();
        table->fill({});
        meter->set(NAN, "—");
        info->clear();
        summary->clear();
        for (int k = 0; k < 4; k++) {
            graphs[k]->showTrack({}, phase);
            boxes[k]->hide();
        }
        if (changed)
            changed();
        return;
    }
    header->show();
    const Row& d = gpus.at(i);
    S id = gpuKey(d);
    if (id != current) {
        table->clearSelection();
        current = id;
    }
    const auto& h = hist[id];
    const bool shared = d["shared_memory"].toBool();
    const bool absolute = shared || !(num(d["total"]) > 0);
    auto clients = d["processes"].toObject();
    const bool showProcesses = !shared || !clients.isEmpty();
    table->setVisible(showProcesses);
    commandStrip->setVisible(showProcesses);
    meterFrame->setVisible(d["gpu"].isDouble());
    graphs[0]->setToolTip(d["memory"].isDouble()
                              ? "GPU utilization in green, memory controller activity in yellow."
                              : "GPU utilization");
    QStringList names = {"GPU Usage History", shared ? "Unified Memory" : "Video Memory",
                         "Video Encode", "Video Decode"};
    for (int k = 0; k < 4; k++) {
        const double currentValue = h[k].points.back()[0];
        boxes[k]->setVisible(std::isfinite(currentValue));
        if (!std::isfinite(currentValue))
            continue;
        const double scale =
            k == 1 && absolute ? std::pow(2, std::ceil(std::log2(h[k].peak()))) : 100.0;
        graphs[k]->showTrack(h[k], phase, scale);
        S value = pct(currentValue);
        if (k == 1)
            value = sizeText(num(d["used"])) +
                    (absolute ? "   Scale  " + sizeText(scale) : " / " + sizeText(num(d["total"])));
        const S full = names[k] + "   " + value;
        if (joined) {
            if (k == 0)
                names[k] = side ? "GPU History" : "GPU Usage History";
            else if (k >= 2)
                names[k] = (k == 2 ? S("Encode") : S("Decode")) + "  " + value;
            else
                names[k] = (shared ? S("Unified") : S("VRAM")) + "  " +
                           (absolute ? sizeText(num(d["used"])) : value);
        }
        boxes[k]->setTitle(joined ? names[k] : full);
        boxes[k]->setToolTip(full);
    }
    bool hasCharts = false;
    for (auto* box : boxes)
        hasCharts |= !box->isHidden();
    charts->setVisible(hasCharts);
    grid->setColumnMinimumWidth(0, joined && !meterFrame->isHidden() ? 91 : 0);
    for (int col = 0; col < 2; col++)
        grid->setColumnStretch(col + 1,
                               !boxes[col]->isHidden() || !boxes[col + 2]->isHidden() ? 1 : 0);
    meter->set(num(d["gpu"]), pct(num(d["gpu"])));
    badges();
    QStringList details, pci;
    if (d["core_clock"].isDouble())
        details << "Core  " + unit(num(d["core_clock"]), " MHz");
    if (d["mem_clock"].isDouble())
        details << "Memory  " + unit(num(d["mem_clock"]), " MHz");

    if (d["memory"].isDouble())
        details << "Memory I/O  " + pct(num(d["memory"]));
    if (d["pstate"].isDouble())
        details << "State  P" + unit(num(d["pstate"]));
    if (!str(d["driver"]).isEmpty())
        details << "Driver  " + str(d["driver"]);
    if (!str(d["bus"]).isEmpty())
        pci << "PCI bus   " + str(d["bus"]);
    if (!missing(d["pcie_gen"]) && !missing(d["pcie_width"]))
        pci << "PCIe Gen " + str(d["pcie_gen"]) + " x" + str(d["pcie_width"]);
    if (!str(d["uuid"]).isEmpty())
        pci << str(d["uuid"]);

    summary->setText(details.join("      "));
    summary->setVisible(!details.isEmpty());
    info->setToolTip(summary->text());
    summary->setToolTip(summary->text());
    device->setToolTip(pci.join("\n"));
    Rows output;
    for (auto it = clients.begin(); it != clients.end(); ++it) {
        auto pid = it.key().toLongLong();
        auto usage = it.value().toObject();
        auto r = index.value(pid);
        if (r.isEmpty())
            r = Row{{"pid", pid}, {"name", usage["name"]}};
        r["vram"] = usage["used"];
        r["engine"] = usage["type"];
        for (S k : {"gpu", "memory", "encoder", "decoder"})
            r[k] = usage.value(k);
        output << r;
    }
    table->fill(output);
    if (changed)
        changed();
}
Drives::Drives() {
    auto* v = column(this, 9, 6);
    scroll = new QScrollArea;
    scroll->setFrameShape(QFrame::NoFrame);
    scroll->setWidgetResizable(true);
    scroll->setVerticalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
    scroll->setMinimumHeight(96);
    auto* stripWidget = new QWidget;
    strip = horizontal(stripWidget, 0, 7);
    empty = label("No physical disk counters available.");
    empty->setAlignment(Qt::AlignCenter);
    strip->addWidget(empty);
    scroll->setWidget(stripWidget);
    v->addWidget(scroll, 4);
    auto* middle = horizontal(nullptr, 0, 9);
    transfer = new QGroupBox("Disk Transfer Rate History");
    auto* t = column(transfer, 0, 5);
    t->setContentsMargins(8, 6, 8, 7);
    graph = new Graph;
    graph->channels = 2;
    graph->second = QColor(yellow);
    graph->setToolTip(
        "Green shows reads and yellow shows writes. The scale follows the visible history.");
    t->addWidget(graph, 1);
    auto* legend = horizontal(nullptr, 0, 5);
    read = label();
    write = label();
    scale = label();
    for (auto* field : {read, write}) {
        auto* mark = new QWidget;
        mark->setFixedSize(17, 11);
        mark->setStyleSheet(field == read ? "background:lime;border:4px solid black;"
                                          : "background:yellow;border:4px solid black;");
        legend->addWidget(mark);
        legend->addWidget(field, 1);
    }
    legend->addWidget(scale);
    t->addLayout(legend);
    middle->addWidget(transfer, 5);
    stats = new Stats("Disk Activity",
                      {"I/O operations/sec", "Read latency", "Write latency", "Avg. queue depth",
                       "In progress", "Total read", "Total written"});
    middle->addWidget(stats, 2);
    v->addLayout(middle, 5);
    auto columns = D_COLUMNS;
#ifdef Q_OS_MACOS
    // IOKit reports transfer counts and latency, but no time busy or queue depth.
    columns.removeIf(
        [](const Col& c) { return c.key == "busy" || c.key == "queue" || c.key == "inflight"; });
#endif
    table = new Table("Drives", columns, {"name"}, "name");
    table->horizontalHeader()->setStretchLastSection(true);
    table->verticalHeader()->setDefaultSectionSize(21);
    table->changed = [this] { redraw(); };
    v->addWidget(table, 4);
    auto* bottom = horizontal();
    count = label();
    readSum = label();
    writeSum = label();
    pressure = label();
    for (auto* l : {count, readSum, writeSum}) {
        bottom->addWidget(l);
        bottom->addStretch();
    }
    bottom->addWidget(pressure);
    pressure->setToolTip(
        "Percentage of time at least one task was stalled on I/O, averaged over 10 seconds.");
    v->addLayout(bottom);
}
bool Drives::eventFilter(QObject* obj, QEvent* event) {
    if (event->type() == QEvent::MouseButtonPress &&
        static_cast<QMouseEvent*>(event)->button() == Qt::LeftButton && names.contains(obj))
        table->pick("name", names.value(obj));
    return false;
}
void Drives::sample(const Row& s) {
    phase++;
    Rows disks = rows(s["disks"]);
    QSet<S> active;
    empty->setVisible(disks.isEmpty());
    for (Row& r : disks) {
        S id = str(r["name"]);
        history[id].push(num(r["read_rate"]), num(r["write_rate"]));
        for (S key : {"iops", "reads", "writes"})
            if (r[key].isDouble())
                r[key] = std::round(num(r[key]));
        if (!r["busy"].isDouble() && !r["temp"].isDouble())
            continue;
        active.insert(id);
        if (!activity.contains(id)) {
            Activity a{new QGroupBox(escape(id) + "   Active Time"), new Graph, new Meter,
                       new QLabel};
            auto* h = horizontal(a.box, 0, 5);
            h->setContentsMargins(8, 6, 8, 7);
            auto* stack = column(nullptr, 0, 1);
            a.meter->setMinimumSize(49, 40);
            a.graph->setMinimumSize(58, 39);
            a.temp->setAlignment(Qt::AlignCenter);
            a.temp->setTextFormat(Qt::RichText);
            stack->addWidget(a.meter, 1);
            stack->addWidget(a.temp);
            h->addLayout(stack);
            h->addWidget(a.graph, 1);
            for (QWidget* widget : QList<QWidget*>{a.box, a.meter, a.graph, a.temp}) {
                names[widget] = id;
                widget->installEventFilter(this);
            }
            strip->addWidget(a.box, 1);
            activity.insert(id, a);
        }
        auto a = activity.value(id);
        const bool hasBusy = r["busy"].isDouble();
        a.box->setTitle(escape(id) + (hasBusy ? "   Active Time" : "   Temperature"));
        a.graph->setVisible(hasBusy);
        a.meter->setVisible(hasBusy);
        a.box->setToolTip(str(r["model"]));
        a.graph->add(num(r["busy"]));
        a.meter->set(num(r["busy"]), pct(num(r["busy"])));
        a.temp->setText(temperature(num(r["temp"])));
        a.temp->setVisible(!a.temp->text().isEmpty());
        a.temp->setToolTip("See View → Temperatures for sensor source and sample age.");
    }
    scroll->setVisible(disks.isEmpty() || !active.isEmpty());
    history.removeIf([&](auto it) {
        return std::none_of(disks.begin(), disks.end(),
                            [&](const Row& r) { return str(r["name"]) == it.key(); });
    });
    for (const auto& id : activity.keys())
        if (!active.contains(id)) {
            names.removeIf([&](auto it) { return it.value() == id; });
            delete activity.take(id).box;
        }
    table->fill(disks);
    if (!disks.isEmpty() && table->item().isEmpty())
        table->selectRow(0);
    count->setText(S::number(disks.size()) +
                   (disks.size() == 1 ? " physical disk" : " physical disks"));
    readSum->setText("Total read   " + rate(sum(disks, "read_rate")));
    writeSum->setText("Total write   " + rate(sum(disks, "write_rate")));
    pressure->setVisible(s["io_pressure"].isDouble());
    pressure->setText("System I/O pressure (10 s)   " + unit(num(s["io_pressure"]), "%", 2));
}
void Drives::redraw() {
    auto r = table->item();
    auto id = str(r["name"]);
    if (current != id) {
        current = id;
        for (auto it = activity.begin(); it != activity.end(); ++it) {
            auto* box = it->box;
            QPalette p = palette();
            p.setColor(QPalette::WindowText, QColor(it.key() == id ? "#0a246a" : "black"));
            box->setPalette(p);
            if (it.key() == id)
                scroll->ensureWidgetVisible(box, 2, 2);
        }
    }
    auto h = history.value(id);
    double limit =
        std::pow(2, std::ceil(std::log2(h.peak(std::clamp(graph->width() / 4, 28, 110)))));
    graph->showTrack(h, phase, limit);
    transfer->setTitle("Disk Transfer Rate History    " + escape(id));
    stats->setTitle("Disk Activity    " + escape(id));
    read->setText("Read   " + rate(num(r["read_rate"])));
    write->setText("Write   " + rate(num(r["write_rate"])));
    scale->setText("Scale   " + (id.isEmpty() ? S("—") : rate(limit)));
    stats->set({unit(num(r["iops"])), unit(num(r["read_ms"]), " ms", 2),
                unit(num(r["write_ms"]), " ms", 2), unit(num(r["queue"]), "", 2),
                format(r["inflight"], "number"), format(r["read"], "size"),
                format(r["write"], "size")});
}
} // namespace ctm
