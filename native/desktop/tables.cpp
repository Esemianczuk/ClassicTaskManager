#include "classic.h"
namespace ctm {
QColor heat(double t) {
    return QColor(t < 60 ? "#006332" : t < 80 ? "#864600" : "#b31316");
}
S temperature(double t, int decimals) {
    if (!std::isfinite(t))
        return {};
    return "<b style='color:" + heat(t).name() + "'>" + unit(t, " °C", decimals) + "</b>";
}
S sizeText(double n) {
    if (!std::isfinite(n))
        return "—";
    static const QStringList names{"B", "KB", "MB", "GB", "TB", "PB"};
    int i = 0;
    while (std::abs(n) >= 1024 && i < 5) {
        n /= 1024;
        i++;
    }
    return unit(n, " " + names[i], !i || n >= 100 ? 0 : 1);
}
S format(Val v, const S& kind) {
    if (missing(v))
        return QStringList{"pct", "rate", "kb", "size", "number", "speed"}.contains(kind) ? "—" : "";
    double n = num(v);
    if (kind == "size")
        return sizeText(n);
    if (kind == "rate")
        return sizeText(n) + "/s";
    if (kind == "pct")
        return n > 0 && n < 0.1 ? "<0.1%" : unit(n, "%", 1);
    if (kind == "temperature")
        return unit(n, " °C", 1);
    if (kind == "kb")
        return QLocale(QLocale::English).toString(v.toInteger() / 1024) + " K";
    if (kind == "number")
        return QLocale(QLocale::English).toString(n, 'f', std::trunc(n) == n ? 0 : 2);
    if (kind == "cpu_time") {
        auto t = v.toInteger(qint64(v.toDouble()));
        return S("%1:%2:%3")
            .arg(t / 3600)
            .arg((t / 60) % 60, 2, 10, QChar('0'))
            .arg(t % 60, 2, 10, QChar('0'));
    }
    if (kind == "stamp")
        return QDateTime::fromSecsSinceEpoch(qint64(v.toDouble())).toString("yyyy-MM-dd HH:mm:ss");
    if (kind == "speed")
        return n >= 1000 ? S::number(n / 1000) + " Gbps" : S::number(n) + " Mbps";
    if (kind == "desktop" && n == -1)
        return "All";
    if (kind == "desktop")
        return S::number(v.toInt() + 1);
    return str(v);
}
QVariant TableModel::headerData(int section, Qt::Orientation orientation, int role) const {
    return orientation == Qt::Horizontal && role == Qt::DisplayRole ? QVariant(cols[section].title)
                                                                    : QVariant();
}
QVariant TableModel::data(const QModelIndex& i, int role) const {
    if (!i.isValid() || i.row() >= dataRows.size())
        return {};
    const Row& r = dataRows[i.row()];
    const Col& c = cols[i.column()];
    Val v = r.value(c.key);
    if (role == Qt::DisplayRole)
        return format(v, c.type);
    if (role == Qt::TextAlignmentRole)
        return int(Qt::AlignVCenter |
                   (!c.type.isEmpty() && c.type != "command" && c.type != "stamp" ? Qt::AlignRight
                                                                                  : Qt::AlignLeft));
    if (role == Qt::ToolTipRole) {
        S tip = format(v, c.type);
        if (c.key == "engine")
            tip = "G = Graphics, C = Compute. An allocation is counted once per device.";
        if (c.key == "name" && !r["exe"].toString().isEmpty())
            tip = r["exe"].toString();
        if (!r["usage_tip"].toString().isEmpty() && i.column() > 1)
            tip = r["usage_tip"].toString();
        return "<qt>" + tip.left(2000).toHtmlEscaped() + "</qt>";
    }
    if (role == Qt::DecorationRole && !i.column() && r.contains("icon_png")) {
        const QString png = r["icon_png"].toString();
        QPixmap pix;
        auto key = QString("app/") + S::number(qHash(png));
        if (!QPixmapCache::find(key, &pix) && png.size() <= 1000000) {
            pix.loadFromData(QByteArray::fromBase64(png.toLatin1()), "PNG");
            if (!pix.isNull())
                QPixmapCache::insert(key, pix);
        }
        if (!pix.isNull())
            return QIcon(pix);
    }
    if (role == Qt::ForegroundRole) {
        if (c.type == "temperature" && v.isDouble())
            return heat(num(v));
        if (r["status"] == "Not Responding" || r["status"] == "Failed")
            return QColor("#a00000");
    }
    return {};
}
class HeatDelegate : public QStyledItemDelegate {
  public:
    using QStyledItemDelegate::QStyledItemDelegate;
    void paint(QPainter* p, const QStyleOptionViewItem& o, const QModelIndex& i) const override {
        if (!(o.state & QStyle::State_Selected))
            return QStyledItemDelegate::paint(p, o, i);
        p->save();
        p->fillRect(o.rect, QColor("#d7ebff"));
        p->setPen(i.data(Qt::ForegroundRole).value<QColor>());
        p->drawText(o.rect.adjusted(3, 0, -4, 0), Qt::AlignRight | Qt::AlignVCenter, i.data().toString());
        p->restore();
    }
};
Table::Table(S n, Cols c, QStringList key, S sort, bool desc, bool multi) : name(n), ids(key) {
    modelData = new TableModel(this, c);
    setModel(modelData);
    setShowGrid(false);
    setWordWrap(false);
    setAccessibleName(name);
    setObjectName(name);
    setMinimumSize(140, 72);
    setIconSize({16, 16});
    setEditTriggers(NoEditTriggers);
    setSelectionBehavior(SelectRows);
    setSelectionMode(multi ? ExtendedSelection : SingleSelection);
    setHorizontalScrollMode(ScrollPerPixel);
    auto* v = verticalHeader();
    v->hide();
    v->setMinimumSectionSize(16);
    v->setDefaultSectionSize(multi ? 20 : 18);
    v->setSectionResizeMode(QHeaderView::Fixed);
    auto* h = horizontalHeader();
    h->setSectionsMovable(true);
    h->setHighlightSections(false);
    h->setMinimumSectionSize(36);
    h->setFixedHeight(22);
    h->setDefaultAlignment(Qt::AlignLeft | Qt::AlignVCenter);
    h->setSortIndicatorShown(true);
    h->setSectionsClickable(true);
    h->setContextMenuPolicy(Qt::CustomContextMenu);
    connect(h, &QHeaderView::customContextMenuRequested, this, &Table::headers);
    for (int i = 0; i < c.size(); i++) {
        setColumnWidth(i, std::abs(c[i].width));
        setColumnHidden(i, c[i].width < 0);
        if (c[i].key == sort)
            h->setSortIndicator(i, desc ? Qt::DescendingOrder : Qt::AscendingOrder);
        if (c[i].type == "temperature")
            setItemDelegateForColumn(i, new HeatDelegate(this));
    }
    connect(h, &QHeaderView::sortIndicatorChanged, this, [this] { fill(modelData->dataRows); });
    connect(selectionModel(), &QItemSelectionModel::selectionChanged, this, [this] {
        if (!busy && changed)
            changed();
    });
    setContextMenuPolicy(Qt::CustomContextMenu);
    connect(this, &QTableView::customContextMenuRequested, this, &Table::popup);
}
Rows Table::selected() const {
    Rows out;
    for (auto i : selectionModel()->selectedRows())
        if (i.row() < modelData->dataRows.size())
            out.append(modelData->dataRows.at(i.row()));
    return out;
}
Row Table::item() const {
    return selected().value(0);
}
S Table::identity(const Row& r) const {
    S result;
    for (const S& k : ids) {
        const auto val = r.value(k);
        result += val.isArray() ? S::fromUtf8(QJsonDocument(val.toArray()).toJson(QJsonDocument::Compact))
                                : str(val);
        result += QChar(0);
    }
    return result;
}
void Table::fill(Rows data, int sticky) {
    if (busy)
        return;
    busy = true;
    auto* h = horizontalHeader();
    int column = std::clamp(h->sortIndicatorSection(), 0, int(modelData->cols.size()) - 1);
    const auto key = modelData->cols.at(column).key;
    const bool desc = h->sortIndicatorOrder() == Qt::DescendingOrder;
    QSet<S> keep;
    for (const auto& row : selected())
        keep.insert(identity(row));
    const auto top = verticalScrollBar()->value(), left = horizontalScrollBar()->value();
    std::stable_sort(data.begin(), data.end(), [&](const Row& a, const Row& b) {
        const Val x = a[key], y = b[key];
        if (missing(x) || missing(y))
            return !missing(x) && missing(y);
        if (x.isDouble() && y.isDouble())
            return desc ? x.toDouble() > y.toDouble() : x.toDouble() < y.toDouble();
        int cmp = str(x).compare(str(y), Qt::CaseInsensitive);
        return desc ? cmp > 0 : cmp < 0;
    });
    // A stable order is common on a monitor. Leave the persistent selection,
    // scroll bars, row anchors and accessibility focus intact in that case.
    auto unchanged = [this](const Row& a, const Row& b) {
        for (const auto& key : ids)
            if (a[key] != b[key])
                return false;
        return true;
    };
    if (sticky < 0 && data.size() == modelData->dataRows.size() &&
        std::equal(data.cbegin(), data.cend(), modelData->dataRows.cbegin(), unchanged)) {
        modelData->dataRows = std::move(data);
        viewport()->update();
        busy = false;
        if (changed)
            changed();
        return;
    }
    modelData->reset(std::move(data));
    if (!keep.isEmpty()) {
        for (int i = 0; i < modelData->rowCount(); i++) {
            if (!keep.contains(identity(modelData->dataRows.at(i))))
                continue;
            auto idx = modelData->index(i, 0);
            selectionModel()->select(idx, QItemSelectionModel::Select | QItemSelectionModel::Rows);
            selectionModel()->setCurrentIndex(idx, QItemSelectionModel::NoUpdate);
        }
    }
    if (sticky >= 0 && sticky < modelData->rowCount() && !selectionModel()->hasSelection())
        selectRow(sticky);
    verticalScrollBar()->setValue(top);
    horizontalScrollBar()->setValue(left);
    busy = false;
    if (changed)
        changed();
}
bool Table::pick(S key, Val value, Val start) {
    for (int i = 0; i < modelData->rowCount(); i++) {
        const auto& r = modelData->dataRows.at(i);
        if (r[key] == value && (missing(start) || r["start"] == start)) {
            selectRow(i);
            scrollTo(modelData->index(i, 0));
            return true;
        }
    }
    clearSelection();
    return false;
}
void Table::headers(QPoint pt) {
    QMenu m;
    command(&m, "Select &Columns...", [this] { columns(); });
    int section = horizontalHeader()->logicalIndexAt(pt);
    command(
        &m, "&Size Column to Fit", [this, section] { resizeColumnToContents(section); }, section >= 0);
    m.addSeparator();
    for (int i = 0; i < modelData->cols.size(); i++) {
        auto* a = command(
            &m, modelData->cols[i].title, [this, i] { setColumnHidden(i, !isColumnHidden(i)); }, i > 0);
        a->setCheckable(true);
        a->setChecked(!isColumnHidden(i));
    }
    m.exec(horizontalHeader()->mapToGlobal(pt));
}
void Table::columns() {
    Classic d(window(), "Select Columns");
    d.content->addWidget(label("Select the columns to show on the " + name + " tab."));
    auto* choices = new QListWidget;
    d.content->addWidget(choices);
    for (int i = 0; i < modelData->cols.size(); i++) {
        auto* item = new QListWidgetItem(modelData->cols[i].title, choices);
        item->setCheckState(isColumnHidden(i) ? Qt::Unchecked : Qt::Checked);
        if (!i)
            item->setFlags(item->flags() & ~Qt::ItemIsEnabled);
    }
    d.buttons();
    d.resize(360, std::min(545, 150 + int(modelData->cols.size()) * 21));
    if (d.exec())
        for (int i = 1; i < choices->count(); i++)
            setColumnHidden(i, choices->item(i)->checkState() != Qt::Checked);
}
void Table::copy() {
    QStringList lines;
    Rows data = selected();
    auto* h = horizontalHeader();
    QStringList titles;
    QList<Col> cols;
    for (int i = 0; i < h->count(); i++) {
        int j = h->logicalIndex(i);
        if (!isColumnHidden(j)) {
            auto col = modelData->cols[j];
            titles << col.title;
            cols << col;
        }
    }
    lines << titles.join("\t");
    for (const auto& r : data) {
        QStringList parts;
        for (const Col& c : cols)
            parts << format(r[c.key], c.type);
        lines << parts.join("\t");
    }
    QApplication::clipboard()->setText(lines.join("\n"));
}
void Table::popup(QPoint pt) {
    auto index = indexAt(pt);
    if (!index.isValid())
        return;
    if (!selectionModel()->isRowSelected(index.row()))
        selectRow(index.row());
    QPoint screen = viewport()->mapToGlobal(pt);
    if (menu)
        menu(item(), screen);
    else {
        QMenu m;
        command(&m, "&Copy\tCtrl+C", [this] { copy(); });
        m.exec(screen);
    }
}
void Table::keyPressEvent(QKeyEvent* e) {
    if (e->matches(QKeySequence::Copy))
        return copy();
    if (e->key() == Qt::Key_Menu || (e->key() == Qt::Key_F10 && (e->modifiers() & Qt::ShiftModifier)))
        return popup(visualRect(currentIndex()).center());
    QTableView::keyPressEvent(e);
}
} // namespace ctm
