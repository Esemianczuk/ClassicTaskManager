#include "classic.h"

// Regenerate the Explorer icon from the caption drawing using a host Qt build.
int main(int argc, char** argv) {
    qputenv("QT_QPA_PLATFORM", "offscreen");
    QGuiApplication app(argc, argv);
    if (argc != 2)
        return 2;
    QFile file(QString::fromLocal8Bit(argv[1]));
    if (!file.open(QIODevice::WriteOnly))
        return 1;
    QDataStream stream(&file);
    stream.setByteOrder(QDataStream::LittleEndian);
    constexpr int sizes[] = {16, 20, 24, 32, 40, 48, 64, 96, 128, 256};
    stream << quint16(0) << quint16(1) << quint16(std::size(sizes));
    QByteArray images;
    for (int size : sizes) {
        QBuffer png;
        if (!png.open(QIODevice::WriteOnly) || !ctm::iconFrame(size).save(&png, "PNG"))
            return 1;
        stream << quint8(size) << quint8(size) << quint16(0) << quint16(1) << quint16(32)
               << quint32(png.size()) << quint32(6 + 16 * std::size(sizes) + images.size());
        images.append(png.data());
    }
    return stream.status() == QDataStream::Ok && file.write(images) == images.size() ? 0 : 1;
}
