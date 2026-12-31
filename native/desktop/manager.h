#pragma once
#include "classic.h"
#include "ctm.h"

namespace ctm {
using Index = QHash<qint64, Row>;
using Point = std::array<double, 3>;
struct Track {
    std::deque<Point> points;
    void push(double a, double b = NAN, double c = NAN) {
        if (points.size() >= 180)
            points.pop_front();
        points.push_back({a, b, c});
    }
    double peak(int count = 110, double minimum = 1024) const;
};
class Graph : public QWidget {
  public:
    Graph();
    Track series;
    int phase = 0, channels = 1;
    double limit = 100;
    QColor second = "#ff2222";
    void add(double, double = NAN, double = NAN);
    void showTrack(const Track&, int, double scale = 100);
    void paintEvent(QPaintEvent*) override;
};
class Meter : public QWidget {
  public:
    Meter();
    void set(double, S, double kernel = NAN);
    void paintEvent(QPaintEvent*) override;

  private:
    double value = NAN, kernel = NAN;
    S text = "—";
};
class Stats : public QGroupBox {
    QList<QLabel*> captions, fields;

  public:
    Stats(S, QStringList);
    void set(QStringList);
};
class Manager;
class Combined;
class Performance : public QWidget {
  public:
    explicit Performance(Manager*);
    void sample(const Row&, bool compact);
    void toggle(bool logical, bool kernel);
    void compact(bool);
    QWidget *processor, *thermal, *details, *charts;
    void present();
    void refreshTemps(bool skipGpu);
    bool eventFilter(QObject*, QEvent*) override;
    void arrange(bool, bool);
    bool joined = false, side = false;
    QHash<S, Track> sensors;
    QGroupBox *cpuBox, *memoryBox;
    Meter *cpu, *memory;
    Graph *memHistory, *all;

  private:
    QLabel *model, *speed, *temps;
    QHash<S, Row> bestTemps;
    bool omitGpu = false;
    QGridLayout* grid;
    Stats *totals, *commit, *physical, *slab, *system;
    QList<Graph*> cores;
    Array ids;
    bool logical = false, kernel = false;
    void rebuild();
};
class Networking : public QWidget {
  public:
    explicit Networking(Manager*);
    void sample(const Row&);
    Table *apps, *adapters;
    QTabWidget* tabs;
    QCheckBox *local, *virt;
    QLineEdit* search;

  private:
    QGroupBox *appBox, *adapterBox;
    Graph *appChart, *adapterChart;
    QLabel *appCaption, *adapterCaption, *note;
    QPushButton *go, *reset;
    QHash<S, Track> plots;
    int phase = 0;
    Rows all, external, devices;
    void filter();
    void filterAdapters();
    void redraw(bool);
};
class Graphics : public QWidget {
  public:
    explicit Graphics(Manager*);
    void present();
    void arrange(bool joined, bool side);
    void selectDevice(int i) { device->setCurrentIndex(i); }
    QWidget *header, *charts, *clients;
    QLabel* error;
    Fn changed;
    bool showsTemperature() const;
    bool hasDevice() const { return !device->isHidden(); }
    bool eventFilter(QObject*, QEvent*) override;
    void sample(const Row&, const Index&);
    Table* table;

  private:
    QComboBox* device;
    QGridLayout* grid;
    QGroupBox* meterFrame;
    QWidget* commandStrip;
    bool joined = false, side = false;
    QLabel *info, *summary;
    friend class Combined;
    void badges();
    Meter* meter;
    Graph* graphs[4];
    QGroupBox* boxes[4];
    QHash<S, std::array<Track, 4>> hist;
    Index index;
    Rows gpus;
    int phase = 0;
    S current;
    void redraw();
};
enum class Layout { Separate, Columns, Rows };
class Combined final : public QScrollArea {
  public:
    explicit Combined(Manager*);
    void setMode(Layout);
    void updateView(bool compact);
    void openClients();
    bool merged() const { return mode != Layout::Separate; }
    Layout mode = Layout::Separate;

  private:
    Manager* manager;
    Performance* perf;
    Graphics* gpu;
    QSplitter* splitter;
    QVBoxLayout* stack;
    QWidget *strip, *accessory;
    QPushButton *system, *processes;
    QToolButton *join, *arrow;
    QLabel* gpuLabel;

    bool small = false;
    bool returnToGpu = false;
    void updateButton();
    void restoreSplit();
    void saveSplit();
};
class Drives : public QWidget {
  public:
    explicit Drives();
    void sample(const Row&);
    Table* table;

  private:
    struct Activity {
        QGroupBox* box;
        Graph* graph;
        Meter* meter;
        QLabel* temp;
    };
    QHash<S, Activity> activity;
    QHash<S, Track> history;
    QHash<QObject*, S> names;
    QHBoxLayout* strip;
    QScrollArea* scroll;
    QLabel *empty, *read, *write, *scale, *count, *readSum, *writeSum, *pressure;
    Graph* graph;
    QGroupBox* transfer;
    Stats* stats;
    int phase = 0;
    S current;
    void redraw();
    bool eventFilter(QObject*, QEvent*) override;
};
class Panel : public Classic {
  public:
    Panel(Manager*, S);
    Manager* owner;
    virtual void sample() = 0;
    void query(Row, std::function<void(Row)>);
    bool pending = false;
};
Row request(Row);
Row target(S op, const Row&);
bool actionable(const Row&);
class Manager final : public Classic {
  public:
    Manager();
    ~Manager() override;
    Row snapshot;
    Index index;
    QTabWidget* tabs;
    QSettings prefs;
    Performance* perf;
    Networking* net;
    Graphics* gpu;
    Combined* combined;
    Drives* drives;
    Table *apps, *proc, *svc, *users;
    Table* current() const;
    void selectPage(int index);
    void go(const Row&);
    void goPid(Val, Val start = {});
    Row process(const Row&) const;
    void processMenu(Row, QPoint);
    void act(Row, S op, Val value = {});
    void execute(Row);
    void properties(Row);
    void tree(Row);
    void resources(bool network = false);
    void temperatures();
    void panel(Panel*);
    void restore();
    void compact();
    void poll(bool force = false);
    void apply(Row);
    void toggle(bool, bool);
    bool eventFilter(QObject*, QEvent*) override;
    void closeEvent(QCloseEvent*) override;
    void changeEvent(QEvent*) override;
    void reject() override { close(); }
    bool paused() const { return !timer.isActive(); }

  private:
    QMenuBar* bar;
    QWidget *wrapper, *status;
    QVBoxLayout* pad;
    QList<QLabel*> labels;
    QList<QPushButton*> userButtons, svcButtons;
    QPushButton *endTask, *switchTo, *endProc, *endTree;
    QCheckBox* allUsers;
    QLineEdit *findProc, *findSvc;
    QLabel *appError, *svcError;
    QMenu *windowMenu, *cpuMenu, *cpuPopup;
    QAction *top, *trayHide, *minSwitch, *kernelThreads, *kernelTimes, *selectColumns, *tempAction,
        *logical, *total;
    QSystemTrayIcon* tray = nullptr;
    QList<Table*> tables;
    QList<QPointer<Panel>> panels;
    QTimer timer, defer;
    QThreadPool sampler;
    QFutureWatcher<Row> watcher{this};
    Row waiting;
    bool sampling = false, forceQueued = false;
    void applyWhenIdle();
    void* core = nullptr;
    int actions = 0;
    bool small = false, closing = false;
    QSize normal;
    void pages();
    void menus();
    void setupTray();
    void speed(int);
    friend class Combined;
    void tabChanged();
    void buttonsChanged();
    void filterProcesses();
    void filterServices();
    void find();
    void windows(QMenu*, Rows);
    void windowAction(S, Rows);
    void service(Row, S);
    void user(Row, S);
    void context(Table*, Row, QPoint);
};
} // namespace ctm
