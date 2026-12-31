#include "classic.h"

// Build Finder and Dock artwork from the same vector drawing as the caption.
int main(int argc, char** argv) {
    qputenv("QT_QPA_PLATFORM", "offscreen");
    QGuiApplication app(argc, argv);
    if (argc != 2)
        return 2;
    QDir dir(QString::fromLocal8Bit(argv[1]));
    for (int size : {16, 32, 128, 256, 512})
        for (int scale : {1, 2}) {
            auto path = dir.filePath(QString("icon_%1x%1%2.png").arg(size).arg(scale == 2 ? "@2x" : ""));
            if (!ctm::iconFrame(size * scale).save(path))
                return 1;
        }
    return 0;
}
