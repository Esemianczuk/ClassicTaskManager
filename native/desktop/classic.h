#pragma once
#include <QtWidgets>
#include <QtConcurrent/QtConcurrentRun>
#include <functional>
#include <cmath>
#include <algorithm>
#include <array>
#include <deque>

namespace ctm {
using Row = QJsonObject;
using Rows = QList<Row>;
using Val = QJsonValue;
using Array = QJsonArray;
using Fn = std::function<void()>;
using S = QString;
inline bool missing(Val v) {
    return v.isNull() || v.isUndefined();
}
inline S str(Val v) {
    return v.isString() ? v.toString() : v.toVariant().toString();
}
inline double num(Val v) {
    return v.toDouble(NAN);
}
inline Rows rows(Val values) {
    Rows out;
    const Array array = values.toArray();
    out.reserve(array.size());
    for (const auto& v : array)
        out.append(v.toObject());
    return out;
}
inline QString escape(const S& s) {
    return S(s).replace("&", "&&");
}
inline S pct(double v) {
    return std::isfinite(v) ? S::number(v, 'f', 0) + "%" : "—";
}
inline S unit(double v, S suffix = "", int digits = 0) {
    return std::isfinite(v) ? S::number(v, 'f', digits) + suffix : "—";
}
S format(Val, const S& kind = "");
S sizeText(double);
S temperature(double, int decimals = 0);
QColor heat(double);
QPixmap iconFrame(int size, double usage = -1);
QIcon icon(double usage = -1);
void initStyle();
void bevel(QPainter&, QRect, const QColor&, const QColor&);
QAction* command(QMenu*, S, Fn, bool enabled = true);
QPushButton* button(S, Fn);
QLabel* label(const S& value = "");
QLineEdit* field(const S& hint);
QVBoxLayout* column(QWidget*, int margin = 8, int spacing = 6);
QHBoxLayout* horizontal(QWidget* parent = nullptr, int margin = 0, int spacing = 6);
QGroupBox* frame(S, QWidget*);
// Keep the original tab widths in device-independent pixels. Wider
// fallback fonts retain enough room for the full label on every OS.
class Tabs final : public QTabWidget {
    class Bar final : public QTabBar {
      protected:
        QSize tabSizeHint(int i) const override {
            static const QHash<S, int> classic = {
                {"Applications", 92}, {"Processes", 80},  {"Services", 71},
                {"Performance", 95},  {"Networking", 87}, {"Users", 55},
                {"GPU", 47},          {"Drives", 59},     {"Adapters", 74}};
            auto size = QTabBar::tabSizeHint(i);
            int width = classic.value(tabText(i));
            if (count() == 8 && window()->width() < 660)
                width -= 6;
            size.setWidth(std::max(size.width(), width));
            return size;
        }
    };

  public:
    Tabs() { setTabBar(new Bar); }
};
class Caption;
class Classic : public QDialog {
  public:
    explicit Classic(QWidget*, S, bool dialog = true);
    QWidget* body;
    Caption* title = nullptr;
    QVBoxLayout* outer;
    QVBoxLayout* content;
    void buttons(const S& ok = "OK", const S& cancel = "Cancel", bool safe = false);

  protected:
    void paintEvent(QPaintEvent*) override;
    void mouseMoveEvent(QMouseEvent*) override;
    void mousePressEvent(QMouseEvent*) override;
    void changeEvent(QEvent*) override;
    Qt::Edges edges(QPoint);
};
class Caption : public QWidget {
  public:
    Caption(Classic*, bool);
    void menu(QPoint);

  private:
    bool dialog;
    QPoint drag;
    void paintEvent(QPaintEvent*) override;
    void mouseDoubleClickEvent(QMouseEvent*) override;
    void mousePressEvent(QMouseEvent*) override;
    void mouseMoveEvent(QMouseEvent*) override;
    void resizeEvent(QResizeEvent*) override;
    void maximize();
    QList<QAbstractButton*> controls;
};
bool message(QWidget*, S title, S text, S primary = "", S detail = "");
void runTask(QWidget*);
struct Col {
    S key, title;
    int width;
    S type;
};
using Cols = QList<Col>;
class TableModel : public QAbstractTableModel {
  public:
    Cols cols;
    Rows dataRows;
    explicit TableModel(QObject* p, Cols c) : QAbstractTableModel(p), cols(std::move(c)) {}
    int rowCount(const QModelIndex& = {}) const override { return int(dataRows.size()); }
    int columnCount(const QModelIndex& = {}) const override { return int(cols.size()); }
    QVariant headerData(int, Qt::Orientation, int) const override;
    QVariant data(const QModelIndex&, int) const override;
    void reset(Rows v) {
        beginResetModel();
        dataRows = std::move(v);
        endResetModel();
    }
};
class Table : public QTableView {
  public:
    Table(S, Cols, QStringList key, S sort, bool descending = false, bool multi = false);
    TableModel* modelData;
    S name;
    Fn changed;
    std::function<void(Row, QPoint)> menu;
    Row item() const;
    Rows selected() const;
    S identity(const Row&) const;
    void fill(Rows, int sticky = -1);
    bool pick(S key, Val value, Val start = Val());
    void copy();
    void columns();
    void popup(QPoint);
    QSize minimumSizeHint() const override { return {140, 80}; }

  private:
    QStringList ids;
    bool busy = false;
    void headers(QPoint);
    void keyPressEvent(QKeyEvent*) override;
};
} // namespace ctm
