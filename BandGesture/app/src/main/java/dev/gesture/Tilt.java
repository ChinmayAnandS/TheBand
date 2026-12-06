package dev.gesture;

/** Sample times in milliseconds and acceleration, including gravity, in m/s². */
final class Tilt {
    private double[] reference, anchor;
    private double sx, sy, sz;
    private long since, previous = -1;
    private boolean armed = true;
    int count;
    double angle = Double.NaN;

    private static double angle(double[] a, double[] b) {
        double dot = a[0]*b[0] + a[1]*b[1] + a[2]*b[2];
        return Math.toDegrees(Math.acos(Math.max(-1, Math.min(1, dot))));
    }

    void sample(long time, double x, double y, double z) {
        if (time <= previous) return;
        if (time - previous > 200) anchor = null;
        previous = time;
        double length = Math.sqrt(x*x + y*y + z*z);
        if (!Double.isFinite(length) || Math.abs(length - 9.80665) > 1.47) {
            anchor = null;
            angle = Double.NaN;
            return;
        }
        double[] unit = {x/length, y/length, z/length};
        angle = reference == null ? Double.NaN : angle(reference, unit);
        if (anchor == null || angle(anchor, unit) > 5) {
            anchor = unit;
            since = time;
            sx = sy = sz = 0;
        }
        sx += unit[0]; sy += unit[1]; sz += unit[2];
        if (reference == null) {
            if (time - since >= 1000) {
                double norm = Math.sqrt(sx*sx + sy*sy + sz*sz);
                reference = new double[]{sx/norm, sy/norm, sz/norm};
                angle = 0;
                anchor = null;
            }
        } else if (time - since >= 300) {
            if (angle <= 20) armed = true;
            if (armed && angle >= 80 && angle <= 100) {
                count++;
                armed = false;
            }
        }
    }
}
