#include "classic.h"
namespace ctm {

static const QColor face("#d4d0c8"), dark("#808080"), shadow("#404040"), blue("#0a246a");
static void drawIcon(QPainter& p, QRectF box, double load = -1) {
    p.save();
    p.translate(box.topLeft());
    p.scale(box.width() / 32, box.height() / 32);
    auto block = [&](int x, int y, int w, int h, const char* c) { p.fillRect(x, y, w, h, QColor(c)); };
    if (load < 0) {
        block(5, 28, 22, 3, "#222938");
        block(7, 27, 18, 3, "#b6becd");
        block(10, 23, 12, 5, "#575f6e");
        block(1, 2, 30, 24, "#192136");
        block(2, 3, 28, 22, "#8f9cb4");
        block(2, 3, 27, 21, "#d7e3f2");
        block(3, 4, 25, 19, "#525a67");
        block(4, 5, 23, 17, "#020c0b");
        for (int i = 5; i < 27; i += 4)
            block(i, 5, 1, 17, "#18442a");
        for (int i = 6; i < 22; i += 4)
            block(4, i, 23, 1, "#18442a");
        p.setRenderHint(QPainter::Antialiasing);
        p.setPen(QPen(QColor("#00ff44"), 1.7, Qt::SolidLine, Qt::SquareCap, Qt::RoundJoin));
        p.drawPolyline(QPolygonF{
            {4, 17}, {8, 17}, {10, 12}, {12, 16}, {15, 7}, {18, 19}, {21, 13}, {23, 15}, {26, 15}});
        block(25, 23, 2, 1, "#34bf53");
    } else {
        block(0, 0, 32, 32, "#202020");
        for (int i = 0; i < 10; i++)
            block(3, 28 - i * 3, 26, 2, i < load / 10 ? "#00ff00" : "#004500");
    }
    p.restore();
}
QPixmap iconFrame(int size, double load) {
    QPixmap pix(size, size);
    pix.fill(Qt::transparent);
    QPainter p(&pix);
    drawIcon(p, pix.rect(), load);
    p.end();
    return pix;
}
QIcon icon(double load) {
    QIcon out;
    for (int n : {16, 20, 24, 32, 40, 48, 64, 96, 128})
        out.addPixmap(iconFrame(n, load));
    return out;
}
void initStyle() {
    QApplication::setStyle("windows");
#ifdef Q_OS_LINUX
    for (S name : {"tahoma", "tahomabd", "ms_sans_serif"})
        QFontDatabase::addApplicationFont("/usr/share/wine/fonts/" + name + ".ttf");
#endif
    QFont font;
#ifdef Q_OS_MACOS
    font.setFamilies({"Tahoma", "Arial", "Helvetica"});
#else
    font.setFamilies({"Tahoma", "Arial", "Liberation Sans", "Helvetica", "Sans Serif"});
#endif
    font.setPixelSize(12);
    font.setHintingPreference(QFont::PreferVerticalHinting);
    font.setStyleStrategy(QFont::PreferAntialias);
    QApplication::setFont(font);
    auto pal = QApplication::style()->standardPalette();
    for (auto role : {QPalette::Window, QPalette::Button})
        pal.setColor(role, face);
    for (auto role : {QPalette::Light, QPalette::Base, QPalette::HighlightedText})
        pal.setColor(role, Qt::white);
    for (auto role :
         {QPalette::WindowText, QPalette::ButtonText, QPalette::Text, QPalette::ToolTipText}) {
        pal.setColor(role, Qt::black);
        pal.setColor(QPalette::Disabled, role, dark);
    }
    pal.setColor(QPalette::Dark, dark);
    pal.setColor(QPalette::Highlight, blue);
    pal.setColor(QPalette::ToolTipBase, QColor("#ffffe1"));
    QApplication::setPalette(pal);
    qApp->setStyleSheet(R"css(
    QToolTip { background: #ffffe1; border: 1px solid #555; color: black; padding: 3px; }
    QMenuBar { padding: 0px; spacing: 0px; }
    QMenuBar::item { padding: 3px 7px; background: transparent; }
    QMenuBar::item:selected { background: palette(highlight); color: white; }
    QMenu::item { padding: 4px 25px 4px 24px; }
    QMenu::item:selected {background: palette(highlight); color: white;}
    QMenu::item:disabled {color:#888;}
    QTabBar::tab { min-height: 20px; }
    QTableView { background: white; color: black; outline: none; }
    QTableView::item { padding: 0 3px; }
    QTableView::item:selected { background: palette(highlight); color: white; }
    QTableView::item:selected:!active {background:#d8d8d8; color:black;}
    QPushButton { min-width: 62px; min-height: 19px; padding: 0 6px; }
    QLineEdit, QComboBox { min-height: 19px; }
)css");
    qApp->setWindowIcon(icon());
}
QAction* command(QMenu* menu, S name, Fn fn, bool enable) {
    auto* a = menu->addAction(name);
    a->setEnabled(enable);
    QObject::connect(a, &QAction::triggered, menu, std::move(fn));
    return a;
}
QPushButton* button(S text, Fn fn) {
    auto* b = new QPushButton(text);
    b->setAutoDefault(false);
    QObject::connect(b, &QPushButton::clicked, b, std::move(fn));
    return b;
}
QLabel* label(const S& text) {
    auto* l = new QLabel(text);
    l->setTextFormat(Qt::PlainText);
    return l;
}
QLineEdit* field(const S& hint) {
    auto* e = new QLineEdit;
    e->setPlaceholderText(hint);
    e->setAccessibleName(hint);
    e->setClearButtonEnabled(true);
    e->setMaximumWidth(270);
    return e;
}
QVBoxLayout* column(QWidget* w, int margin, int gap) {
    auto* v = new QVBoxLayout(w);
    v->setContentsMargins(margin, margin, margin, margin);
    v->setSpacing(gap);
    return v;
}
QHBoxLayout* horizontal(QWidget* w, int margin, int gap) {
    auto* h = new QHBoxLayout(w);
    h->setContentsMargins(margin, margin, margin, margin);
    h->setSpacing(gap);
    return h;
}
QGroupBox* frame(S title, QWidget* child) {
    auto* box = new QGroupBox(title);
    auto* l = column(box, 0);
    l->setContentsMargins(8, 6, 8, 8);
    l->addWidget(child);
    return box;
}
// Solid rectangles snap to device pixels at fractional scale factors. A stroked
// one-pixel line could otherwise straddle two pixels and soften both corners.
void bevel(QPainter& p, QRect r, const QColor& hi, const QColor& lo) {
    p.fillRect(r.x(), r.y(), r.width(), 1, hi);
    p.fillRect(r.x(), r.y(), 1, r.height(), hi);
    p.fillRect(r.right(), r.y(), 1, r.height(), lo);
    p.fillRect(r.x(), r.bottom(), r.width(), 1, lo);
}
class Control final : public QAbstractButton {
    int kind;

  public:
    Control(QWidget* parent, int k) : QAbstractButton(parent), kind(k) {
        setFocusPolicy(Qt::NoFocus);
        setAccessibleName(QStringList{"Close", "Maximize", "Minimize"}[kind]);
        setToolTip(accessibleName());
    }
    void paintEvent(QPaintEvent*) override {
        QPainter p(this);
        p.fillRect(rect(), face);
        bevel(p, rect(), isDown() ? shadow : Qt::white, isDown() ? Qt::white : shadow);
        bevel(p, rect().adjusted(1, 1, -1, -1), isDown() ? dark : face, isDown() ? face : dark);
        if (isDown())
            p.translate(1, 1);
        if (kind == 0) {
            p.setRenderHint(QPainter::Antialiasing);
            p.setPen(QPen(Qt::black, 1.8, Qt::SolidLine, Qt::FlatCap));
            p.drawLine(QLineF(4, 3.5, 12, 10.5));
            p.drawLine(QLineF(4, 10.5, 12, 3.5));
        } else if (kind == 2)
            p.fillRect(4, 9, 6, 2, Qt::black);
        else {
            auto box = [&](QRect r) {
                p.fillRect(r, face);
                bevel(p, r, Qt::black, Qt::black);
                p.fillRect(r.x(), r.y(), r.width(), 2, Qt::black);
            };
            if (window()->isMaximized()) {
                box({6, 3, 7, 6});
                box({3, 5, 7, 6});
            } else
                box({3, 3, 10, 8});
        }
    }
};
Caption::Caption(Classic* parent, bool isDialog) : QWidget(parent), dialog(isDialog) {
    setFixedHeight(20);
    for (int i = 0; i < (dialog ? 1 : 3); i++) {
        auto* b = new Control(this, i);
        controls.append(b);
        connect(b, &QAbstractButton::clicked, this, [this, i] {
            if (i == 0)
                window()->close();
            else if (i == 1)
                maximize();
            else
                window()->showMinimized();
        });
    }
}
void Caption::paintEvent(QPaintEvent*) {
    QPainter p(this);
    bool active = window()->isActiveWindow();
    QLinearGradient g(0, 0, width(), 0);
    g.setColorAt(0, active ? blue : dark);
    g.setColorAt(1, QColor(active ? "#a6caf0" : "#c0c0c0"));
    p.fillRect(rect(), g);
    drawIcon(p, {3, 2, 16, 16});
    QFont f = font();
    f.setBold(true);
    p.setFont(f);
    p.setPen(active ? Qt::white : QColor("#e3e3e3"));
    QRect textBox(23, 0, controls.last()->x() - 27, height());
    p.drawText(textBox, Qt::AlignVCenter,
               p.fontMetrics().elidedText(window()->windowTitle(), Qt::ElideRight, textBox.width()));
}
void Caption::resizeEvent(QResizeEvent*) {
    int x = width() - 2;
    for (auto* b : controls) {
        x -= 16;
        b->setGeometry(x, 3, 16, 14);
        if (b == controls.first())
            x -= 2;
    }
}
void Caption::maximize() {
    if (!dialog) {
        if (window()->isMaximized())
            window()->showNormal();
        else
            window()->showMaximized();
    }
}
void Caption::menu(QPoint pt) {
    QMenu m;
    if (!dialog) {
        command(&m, "&Restore", [this] { window()->showNormal(); }, window()->isMaximized());
        command(&m, "Mi&nimize", [this] { window()->showMinimized(); });
        command(&m, "Ma&ximize", [this] { maximize(); }, !window()->isMaximized());
        m.addSeparator();
    }
    command(&m, "&Close\tAlt+F4", [this] { window()->close(); });
    m.exec(pt);
}
void Caption::mouseDoubleClickEvent(QMouseEvent* e) {
    if (e->button() == Qt::LeftButton)
        maximize();
}
void Caption::mousePressEvent(QMouseEvent* e) {
    if (e->button() == Qt::RightButton || e->position().x() < 20) {
        menu(e->globalPosition().toPoint());
        return;
    }
    if (e->button() == Qt::LeftButton) {
        drag = e->globalPosition().toPoint() - window()->pos();
        window()->windowHandle()->startSystemMove();
    }
}
void Caption::mouseMoveEvent(QMouseEvent* e) {
    if ((e->buttons() & Qt::LeftButton) && !window()->isMaximized())
        window()->move(e->globalPosition().toPoint() - drag);
}
Classic::Classic(QWidget* parent, S caption, bool dialog)
    : QDialog(parent, (dialog ? Qt::Dialog : Qt::Window) | Qt::FramelessWindowHint) {
    setWindowTitle(caption);
    setMouseTracking(true);
    outer = column(this, 4, 0);
    title = new Caption(this, dialog);
    outer->addWidget(title);
    body = new QWidget;
    body->setAutoFillBackground(true);
    outer->addWidget(body, 1);
    content = column(body, dialog ? 10 : 0, dialog ? 7 : 0);
}
void Classic::paintEvent(QPaintEvent*) {
    QPainter p(this);
    p.fillRect(rect(), face);
    bevel(p, rect(), face, shadow);
    bevel(p, rect().adjusted(1, 1, -1, -1), Qt::white, dark);
}
void Classic::changeEvent(QEvent* e) {
    QDialog::changeEvent(e);
    if (title)
        title->update();
}
Qt::Edges Classic::edges(QPoint at) {
    Qt::Edges sides;
    if (isMaximized())
        return sides;
    if (at.x() < 4)
        sides |= Qt::LeftEdge;
    if (at.x() >= width() - 4)
        sides |= Qt::RightEdge;
    if (at.y() < 4)
        sides |= Qt::TopEdge;
    if (at.y() >= height() - 4)
        sides |= Qt::BottomEdge;
    return sides;
}
void Classic::mouseMoveEvent(QMouseEvent* e) {
    auto s = edges(e->position().toPoint());
    bool v = s & (Qt::TopEdge | Qt::BottomEdge), h = s & (Qt::LeftEdge | Qt::RightEdge);
    if (v && h)
        setCursor(bool(s & Qt::TopEdge) == bool(s & Qt::LeftEdge) ? Qt::SizeFDiagCursor
                                                                  : Qt::SizeBDiagCursor);
    else if (v)
        setCursor(Qt::SizeVerCursor);
    else if (h)
        setCursor(Qt::SizeHorCursor);
    else
        unsetCursor();
}
void Classic::mousePressEvent(QMouseEvent* e) {
    auto s = edges(e->position().toPoint());
    if (e->button() == Qt::LeftButton && s)
        windowHandle()->startSystemResize(s);
}
void Classic::buttons(const S& ok, const S& cancel, bool safe) {
    auto* h = horizontal();
    h->addStretch();
    auto* acceptButton = button(ok, [this] { accept(); });
    h->addWidget(acceptButton);
    auto* focus = acceptButton;
    if (!cancel.isEmpty()) {
        auto* b = button(cancel, [this] { reject(); });
        h->addWidget(b);
        if (safe)
            focus = b;
    }
    content->addLayout(h);
    focus->setDefault(true);
    focus->setFocus();
}
bool message(QWidget* parent, S title, S text, S primary, S detail) {
    Classic d(parent, title);
    d.resize(465, 90);
    auto* box = horizontal(nullptr, 0, 11);
    auto* symbol = label();
    auto type = primary.isEmpty() ? QStyle::SP_MessageBoxInformation : QStyle::SP_MessageBoxWarning;
    symbol->setPixmap(
        qApp->style()->standardIcon(type).pixmap(QSize(32, 32), parent->devicePixelRatioF()));
    box->addWidget(symbol, 0, Qt::AlignTop);
    auto* l = label(text);
    l->setMinimumWidth(320);
    l->setWordWrap(true);
    l->setTextInteractionFlags(Qt::TextSelectableByMouse);
    box->addWidget(l, 1);
    d.content->addLayout(box);
    if (!detail.isEmpty()) {
        auto* data = new QPlainTextEdit(detail);
        data->setReadOnly(true);
        d.content->addWidget(data, 1);
        d.resize(535, 350);
    }
    d.buttons(primary.isEmpty() ? "OK" : primary, primary.isEmpty() ? "" : "Cancel", true);
    return d.exec() == QDialog::Accepted;
}
void runTask(QWidget* parent) {
    Classic d(parent, "Create New Task");
    d.resize(428, 150);
    auto* head = horizontal();
    auto* graphic = label();
    graphic->setPixmap(parent->windowIcon().pixmap(QSize(32, 32), parent->devicePixelRatioF()));
    head->addWidget(graphic);
    auto* instructions =
        label("Type the name of a program, folder, document, or Internet resource to open.");
    instructions->setWordWrap(true);
    head->addWidget(instructions, 1);
    d.content->addLayout(head);
    auto* h = horizontal();
    auto* caption = new QLabel("&Open:");
    h->addWidget(caption);
    auto* input = new QLineEdit;
    caption->setBuddy(input);
    h->addWidget(input, 1);
    d.content->addLayout(h);
    auto* buttons = horizontal();
    buttons->addStretch();
    auto* ok = button("OK", [&] { d.accept(); });
    ok->setDefault(true);
    buttons->addWidget(ok);
    buttons->addWidget(button("Cancel", [&] { d.reject(); }));
    buttons->addWidget(button("Browse...", [&] {
        auto path = QFileDialog::getOpenFileName(&d, "Browse");
        if (!path.isEmpty())
            input->setText(path);
    }));
    d.content->addLayout(buttons);
    input->setFocus();
    if (d.exec() != QDialog::Accepted)
        return;
    S path = input->text().trimmed();
    if (path.isEmpty())
        return;
    if (path.startsWith("~/"))
        path.replace(0, 1, QDir::homePath());
    QFileInfo info(path);
    if (info.isDir() || (info.exists() && !info.isExecutable()) || path.startsWith("https://") ||
        path.startsWith("http://") || path.startsWith("mailto:") || path.startsWith("file://")) {
        if (!QDesktopServices::openUrl(info.exists() ? QUrl::fromLocalFile(path) : QUrl(path)))
            message(parent, "Create New Task", "Unable to open this resource.");
        return;
    }
    auto args = info.exists() ? QStringList{path} : QProcess::splitCommand(path);
    if (args.isEmpty())
        return;
    auto program = args.takeFirst();
    if (!QProcess::startDetached(program, args))
        message(parent, "Create New Task",
                "Unable to find the specified program. Please check its name and try again.");
}
} // namespace ctm
