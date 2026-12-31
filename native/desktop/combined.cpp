#include "manager.h"

namespace ctm {
namespace {
// The menu is a pair of large, keyboard-accessible miniature previews. Paint at
// the target DPR, as we do for the full-size graphs.
class LayoutTile final : public QToolButton {
    bool side;

  public:
    explicit LayoutTile(bool columns) : side(columns) {
        setText(side ? "Side by side" : "Stacked");
        setAccessibleName(text());
        setObjectName(text());
        setFixedSize(109, 76);
        setFocusPolicy(Qt::StrongFocus);
    }
    void enterEvent(QEnterEvent* e) override {
        setFocus(Qt::MouseFocusReason);
        QToolButton::enterEvent(e);
    }
    void paintEvent(QPaintEvent*) override {
        QPainter p(this);
        const bool selected = isDown() || isChecked();
        QColor face = palette().button().color(), gray("#808080"), dark("#404040");
        p.fillRect(rect(), face);
        bevel(p, rect(), selected ? dark : Qt::white, selected ? Qt::white : dark);
        bevel(p, rect().adjusted(1, 1, -1, -1), selected ? gray : face, selected ? face : gray);
        if (isDown())
            p.translate(1, 1);
        for (int i : {0, 1}) {
            QRect r = side ? QRect(8 + i * 48, 7, 45, 42) : QRect(8, 7 + i * 23, 93, 19);
            p.fillRect(r, Qt::black);
            bevel(p, r, gray, Qt::white);
            p.save();
            p.translate(r.topLeft());
            p.setClipRect(1, 1, r.width() - 2, r.height() - 2);
            p.setPen(QColor("#005400"));
            for (int x = 4; x < r.width(); x += 7)
                p.drawLine(x, 0, x, r.height());
            for (int y = 5; y < r.height(); y += 7)
                p.drawLine(0, y, r.width(), y);
            p.setPen(Qt::white);
            p.drawText(QRect(1, side ? 3 : 1, 41, 16), Qt::AlignCenter, i ? "GPU" : "CPU");
            p.setRenderHint(QPainter::Antialiasing);
            p.setPen(QPen(QColor(i ? "#ffff00" : "#00ff00"), 1.35));
            p.translate(side ? 1 : 40, r.height() - 4);
            p.scale(side ? 1.0 : 1.25, side ? 1.5 : 1.0);
            p.drawPolyline(QPolygonF{{0, -1},
                                     {6, -1},
                                     {9, -6},
                                     {12, -3},
                                     {18, -4},
                                     {22, -11},
                                     {25, -5},
                                     {31, -4},
                                     {35, -7},
                                     {39, -2},
                                     {44, -3}});
            p.restore();
        }
        QRect caption(5, 52, width() - 10, 19);
        if (hasFocus()) {
            p.fillRect(caption, palette().highlight());
            p.setPen(Qt::white);
        } else
            p.setPen(Qt::black);
        p.drawText(caption, Qt::AlignCenter, text());
    }
};
class LayoutMenu final : public QMenu {
    LayoutTile *left, *right;

  public:
    explicit LayoutMenu(Combined* parent) : QMenu(parent) {
        setObjectName("History layout");
        auto* item = new QWidgetAction(this);
        auto* panel = new QWidget;
        auto* row = horizontal(panel, 4, 4);
        left = new LayoutTile(true);
        right = new LayoutTile(false);
        for (auto* tile : {left, right}) {
            row->addWidget(tile);
            tile->setCheckable(true);
            tile->installEventFilter(this);
            connect(tile, &QToolButton::clicked, this, [this, tile, parent] {
                close();
                parent->setMode(tile == left ? Layout::Columns : Layout::Rows);
            });
        }
        item->setDefaultWidget(panel);
        addAction(item);
    }
    void choose(QWidget* anchor, Layout mode) {
        left->setChecked(mode == Layout::Columns);
        right->setChecked(mode == Layout::Rows);
        popup(anchor->mapToGlobal(
            QPoint(anchor->width() / 2 - sizeHint().width() / 2, anchor->height() + 3)));
        (mode == Layout::Rows ? right : left)->setFocus(Qt::PopupFocusReason);
    }
    // QToolButton can move focus out of a QWidgetAction before the key
    // reaches the menu. Handle navigation at the focused tile as well.
    bool eventFilter(QObject* object, QEvent* event) override {
        if ((object == left || object == right) && event->type() == QEvent::KeyPress &&
            navigate(static_cast<QKeyEvent*>(event)->key()))
            return true;
        return QMenu::eventFilter(object, event);
    }
    void keyPressEvent(QKeyEvent* event) override {
        if (!navigate(event->key()))
            QMenu::keyPressEvent(event);
    }
    bool navigate(int key) {
        switch (key) {
        case Qt::Key_Left:
        case Qt::Key_Up:
            left->setFocus(Qt::TabFocusReason);
            return true;
        case Qt::Key_Right:
        case Qt::Key_Down:
            right->setFocus(Qt::TabFocusReason);
            return true;
        case Qt::Key_Return:
        case Qt::Key_Enter:
            (right->hasFocus() ? right : left)->click();
            return true;
        default:
            return false;
        }
    }
};

class JoinButton final : public QToolButton {
  public:
    JoinButton() {
        setFixedSize(21, 17);
        setFocusPolicy(Qt::StrongFocus);
    }
    void paintEvent(QPaintEvent*) override {
        QPainter p(this);
        bool down = isDown();
        QColor face = palette().button().color(), gray("#808080"), dark("#404040");
        p.fillRect(rect(), face);
        bevel(p, rect(), down ? dark : Qt::white, down ? Qt::white : dark);
        bevel(p, rect().adjusted(1, 1, -1, -1), down ? gray : face, down ? face : gray);
        if (down)
            p.translate(1, 1);
        QColor ink = underMouse() ? palette().highlight().color() : Qt::black;
        p.fillRect(5, 7, 10, 2, ink);
        if (text() == "+")
            p.fillRect(9, 3, 2, 10, ink);
        if (hasFocus() && !underMouse()) {
            p.setPen(QPen(ink, 1, Qt::DotLine));
            p.drawRect(rect().adjusted(3, 2, -4, -4));
        }
    }
};

class Divider final : public QSplitterHandle {
  public:
    using QSplitterHandle::QSplitterHandle;
    void paintEvent(QPaintEvent*) override {
        QPainter p(this);
        p.fillRect(rect(), palette().window());
        bool side = orientation() == Qt::Horizontal;
        auto mid = rect().center();
        for (int i = -10; i <= 10; i += 5) {
            auto c = mid + (side ? QPoint(0, i) : QPoint(i, 0));
            bevel(p, QRect(c - QPoint(1, 1), QSize(3, 3)), Qt::white, QColor("#808080"));
        }
    }
};
class ChartSplitter final : public QSplitter {
    QSplitterHandle* createHandle() override { return new Divider(orientation(), this); }
};
} // namespace

Combined::Combined(Manager* owner)
    : QScrollArea(owner->perf), manager(owner), perf(owner->perf), gpu(owner->gpu) {
    hide();
    setFrameShape(QFrame::NoFrame);
    setWidgetResizable(true);
    auto* surface = new QWidget;
    stack = column(surface, 0, 4);
    setWidget(surface);
    splitter = new ChartSplitter;
    splitter->setChildrenCollapsible(false);
    splitter->setHandleWidth(9);
    splitter->setObjectName("History panes");
    stack->addWidget(splitter, 1);
    connect(splitter, &QSplitter::splitterMoved, this, [this] { saveSplit(); });

    strip = new QWidget;
    auto* controls = horizontal(strip);
    stack->addWidget(strip);
    system = new QPushButton("&System");
    processes = new QPushButton("&GPU Processes");
    processes->setObjectName("GPU processes");
    system->setObjectName("System details");
    for (auto* b : {system, processes}) {
        controls->addWidget(b);
        b->setCheckable(true);
        b->setAutoDefault(false);
        connect(b, &QPushButton::clicked, this, [this, b](bool checked) {
            if (checked)
                (b == system ? processes : system)->setChecked(false);
            updateView(small);
            if (checked)
                QTimer::singleShot(0, this, [this] {
                    if (merged())
                        verticalScrollBar()->setValue(verticalScrollBar()->maximum());
                });
        });
    }
    auto* bar = owner->tabs->tabBar();
    accessory = new QWidget(bar);
    auto* row = horizontal(accessory, 0, 0);
    join = new JoinButton;
    join->setObjectName("Combine");
    row->addWidget(join);
    arrow = new QToolButton;
    arrow->setAutoRaise(false);
    arrow->setArrowType(Qt::DownArrow);
    arrow->setFixedSize(14, 17);
    arrow->setObjectName("Layout");
    arrow->setFocusPolicy(Qt::StrongFocus);
    arrow->setAccessibleName("Choose Performance and GPU layout");
    arrow->setToolTip(arrow->accessibleName());
    row->addWidget(arrow);
    gpuLabel = label("  GPU");
    gpuLabel->setAttribute(Qt::WA_TransparentForMouseEvents);
    row->addWidget(gpuLabel);
    updateButton();
    bar->setTabButton(owner->tabs->indexOf(perf), QTabBar::RightSide, accessory);

    auto* picker = new LayoutMenu(this);
    auto showMenu = [this, picker] { picker->choose(accessory, mode); };
    connect(join, &QToolButton::clicked, this, [this, showMenu] {
        if (merged())
            setMode(Layout::Separate);
        else
            showMenu();
    });
    connect(arrow, &QToolButton::clicked, this, showMenu);
    gpu->changed = [this] {
        if (merged())
            updateView(small);
    };
}

void Combined::updateButton() {
    join->setText(merged() ? "−" : "+");
    join->setAccessibleName(merged() ? "Separate Performance and GPU"
                                     : "Combine Performance and GPU");
    join->setToolTip(join->accessibleName());
    gpuLabel->setVisible(merged());
    accessory->setFixedSize(35 + (merged() ? gpuLabel->sizeHint().width() : 0), 17);
}

void Combined::setMode(Layout next) {
    auto* tabs = manager->tabs;
    const bool wasMerged = merged();
    if (!wasMerged)
        returnToGpu = tabs->currentWidget() == gpu;
    mode = next;
    perf->arrange(merged(), mode == Layout::Columns);
    updateButton();
    tabs->setCurrentWidget(perf);
    tabs->setTabVisible(tabs->indexOf(gpu), !merged());
    if (merged()) {
        if (!wasMerged) {
            // Move the live widgets, never recreate charts, poll or duplicate a table.
            stack->insertWidget(0, perf->processor);
            stack->insertWidget(1, gpu->header);
            stack->insertWidget(2, gpu->error);
            splitter->addWidget(perf->charts);
            splitter->addWidget(gpu->charts);
            auto* controls = static_cast<QHBoxLayout*>(strip->layout());
            controls->insertWidget(0, perf->thermal, 1);
            stack->addWidget(perf->details);
            stack->addWidget(gpu->clients);
            static_cast<QVBoxLayout*>(perf->layout())->addWidget(this, 1);
            gpu->clients->setMaximumHeight(215);
            gpu->table->setMinimumHeight(98);
            perf->charts->show();
            show();
        }
        splitter->setOrientation(mode == Layout::Columns ? Qt::Horizontal : Qt::Vertical);
        gpu->arrange(true, mode == Layout::Columns);
        updateView(manager->small);
        restoreSplit();
        QTimer::singleShot(0, this, [this] {
            if (merged())
                restoreSplit();
        });
    } else if (wasMerged) {
        hide();
        perf->layout()->removeWidget(this);
        perf->present();
        perf->compact(manager->small);
        gpu->clients->setMaximumHeight(QWIDGETSIZE_MAX);
        gpu->table->setMinimumHeight(0);
        gpu->present();
        if (returnToGpu)
            tabs->setCurrentWidget(gpu);
    }
    manager->prefs.setValue("combined", mode == Layout::Rows      ? "stacked"
                                        : mode == Layout::Columns ? "side-by-side"
                                                                  : "separate");
    manager->tabChanged();
}

void Combined::updateView(bool compact) {
    small = compact;
    const bool before = !gpu->clients->isHidden();
    perf->processor->setVisible(!small);
    gpu->error->setVisible(!gpu->error->text().isEmpty());
    gpu->header->setVisible(!small && gpu->hasDevice());
    perf->refreshTemps(gpu->showsTemperature());
    strip->setVisible(!small);
    perf->thermal->setVisible(!perf->sensors.isEmpty());
    perf->details->setVisible(!small && system->isChecked());
    const bool available = !gpu->table->isHidden();
    processes->setVisible(available);
    processes->setText("&GPU Processes (" + S::number(gpu->table->modelData->rowCount()) + ")");
    gpu->clients->setVisible(!small && available && processes->isChecked());
    if (before != !gpu->clients->isHidden()) {
        gpu->badges();
        if (manager->tabs->currentWidget() == perf)
            manager->tabChanged();
    }
}
void Combined::openClients() {
    if (!processes->isChecked())
        processes->click();
}
void Combined::saveSplit() {
    auto sizes = splitter->sizes();
    if (sizes.size() == 2 && sizes[0] > 0 && sizes[1] > 0)
        manager->prefs.setValue(mode == Layout::Columns ? "split/columns" : "split/rows",
                                double(sizes[0]) / (sizes[0] + sizes[1]));
}
void Combined::restoreSplit() {
    auto fraction =
        manager->prefs.value(mode == Layout::Columns ? "split/columns" : "split/rows", 0.5)
            .toDouble();
    const int left = qRound(std::clamp(fraction, 0.05, 0.95) * 10000);
    splitter->setSizes({left, 10000 - left});
}
} // namespace ctm
