package app.inkpulse.companion;

import android.annotation.SuppressLint;
import android.content.Context;
import android.graphics.*;
import android.hardware.camera2.*;
import android.media.Image;
import android.media.ImageReader;
import android.os.*;
import android.util.Size;
import android.view.WindowManager;
import com.facebook.react.bridge.Promise;
import java.io.*;
import java.net.*;
import java.nio.ByteBuffer;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicBoolean;

/** One foreground-only share. No recorder, microphone, filesystem or frame queue. */
final class FrontStream {
    interface Ended { void end(FrontStream source, String reason); }
    final String id;
    private final Context context;
    private final Ended ended;
    private final HandlerThread thread = new HandlerThread("InkCamera");
    private final ExecutorService sender = Executors.newSingleThreadExecutor();
    private final Handler handler;
    private final AtomicBoolean closed = new AtomicBoolean(), uploading = new AtomicBoolean();
    private Promise ready;
    private CameraDevice device;
    private CameraCaptureSession capture;
    private ImageReader reader;
    private volatile HttpURLConnection request;
    private int sensorAngle;
    private long lastFrame, lastSuccess;

    FrontStream(Context context, String id, Promise ready, Ended ended) {
        this.context = context; this.id = id; this.ready = ready; this.ended = ended;
        thread.start();
        handler = new Handler(thread.getLooper());
    }
    void start() { handler.post(this::open); }
    private void fail(String message) { if (!closed.get()) ended.end(this, message); }

    @SuppressLint("MissingPermission")
    private void open() {
        if (closed.get()) return;
        try {
            CameraManager manager = context.getSystemService(CameraManager.class);
            for (String camera : manager.getCameraIdList()) {
                CameraCharacteristics info = manager.getCameraCharacteristics(camera);
                if (!Objects.equals(info.get(CameraCharacteristics.LENS_FACING), CameraCharacteristics.LENS_FACING_FRONT)) continue;
                Size[] sizes = info.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
                                   .getOutputSizes(ImageFormat.YUV_420_888);
                if (sizes == null || sizes.length == 0) continue;
                Size size = Arrays.stream(sizes).min(Comparator.comparingLong(s ->
                    Math.abs((long)s.getWidth() - 640) + Math.abs((long)s.getHeight() - 480))).get();
                sensorAngle = info.get(CameraCharacteristics.SENSOR_ORIENTATION);
                reader = ImageReader.newInstance(size.getWidth(), size.getHeight(), ImageFormat.YUV_420_888, 2);
                reader.setOnImageAvailableListener(this::frame, handler);
                manager.openCamera(camera, new CameraDevice.StateCallback() {
                    @Override public void onOpened(CameraDevice camera) {
                        if (closed.get()) { camera.close(); return; }
                        device = camera; configure();
                    }
                    @Override public void onDisconnected(CameraDevice camera) { camera.close(); fail("前置摄像头已断开，共享已暂停。"); }
                    @Override public void onError(CameraDevice camera, int error) { camera.close(); fail("前置摄像头暂不可用，共享已暂停。"); }
                }, handler);
                lastSuccess = SystemClock.elapsedRealtime();
                handler.postDelayed(this::watch, 1500);
                return;
            }
            fail("此设备没有可用的前置摄像头。");
        } catch (Exception e) { fail("无法打开前置摄像头，请检查相机权限。"); }
    }

    private void watch() {
        if (closed.get()) return;
        if (SystemClock.elapsedRealtime() - lastSuccess > 5000) fail("课堂画面连接超时，共享已暂停。");
        else handler.postDelayed(this::watch, 1000);
    }
    private void configure() {
        try {
            device.createCaptureSession(Collections.singletonList(reader.getSurface()), new CameraCaptureSession.StateCallback() {
                @Override public void onConfigured(CameraCaptureSession session) {
                    if (closed.get()) { session.close(); return; }
                    capture = session;
                    try {
                        CaptureRequest.Builder builder = device.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW);
                        builder.addTarget(reader.getSurface());
                        session.setRepeatingRequest(builder.build(), null, handler);
                    } catch (Exception e) { fail("前置摄像头未能开始采集。"); }
                }
                @Override public void onConfigureFailed(CameraCaptureSession session) { fail("前置摄像头画面配置失败。"); }
            }, handler);
        } catch (Exception e) { fail("前置摄像头未能开始采集。"); }
    }

    private void frame(ImageReader source) {
        try (Image img = source.acquireLatestImage()) {
            long now = SystemClock.elapsedRealtime();
            if (closed.get() || img == null || now - lastFrame < 110 || !uploading.compareAndSet(false, true)) return;
            lastFrame = now;
            long timestamp = System.currentTimeMillis();
            int rotation = context.getSystemService(WindowManager.class).getDefaultDisplay().getRotation();
            int degrees = (sensorAngle + rotation * 90) % 360;
            byte[] data = jpeg(img, degrees);
            sender.execute(() -> send(data, timestamp));
        } catch (Exception e) { fail("摄像头画面处理失败，共享已暂停。"); }
    }

    /** Pack each YUV plane respecting Android row/pixel strides and rotate to screen orientation. */
    private static byte[] jpeg(Image img, int degrees) {
        int width = img.getWidth(), height = img.getHeight();
        int outputWidth = degrees % 180 == 0 ? width : height;
        int outputHeight = degrees % 180 == 0 ? height : width;
        byte[] nv21 = new byte[width * height * 3 / 2];
        Image.Plane[] planes = img.getPlanes();
        for (int p = 0; p < 3; p++) {
            int w = p == 0 ? width : width/2, h = p == 0 ? height : height/2;
            int step = p == 0 ? 1 : 2, base = p == 0 ? 0 : width * height + (p == 1 ? 1 : 0);
            int stride = planes[p].getRowStride(), pixel = planes[p].getPixelStride();
            ByteBuffer buffer = planes[p].getBuffer().duplicate();
            int first = buffer.position();
            byte[] row = new byte[(w - 1) * pixel + 1];
            for (int y = 0; y < h; y++) {
                buffer.position(first + y * stride);
                buffer.get(row);
                int dst, advance;
                switch (degrees) {
                    case 90: dst = h-1-y; advance = h; break;
                    case 180: dst = (h-1-y)*w + w-1; advance = -1; break;
                    case 270: dst = (w-1)*h + y; advance = -h; break;
                    default: dst = y*w; advance = 1;
                }
                dst = base + dst*step;
                for (int x = 0; x < w; x++, dst += advance*step) nv21[dst] = row[x*pixel];
            }
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream(32768);
        if (!new YuvImage(nv21, ImageFormat.NV21, outputWidth, outputHeight, null)
                .compressToJpeg(new Rect(0,0,outputWidth,outputHeight), 72, out)) throw new IllegalStateException();
        return out.toByteArray();
    }

    private void send(byte[] jpeg, long timestamp) {
        HttpURLConnection conn = null;
        try {
            if (closed.get()) return;
            conn = (HttpURLConnection)new URL("http://127.0.0.1:17864/api/live/frame?shareId=" + id).openConnection(Proxy.NO_PROXY);
            request = conn;
            if (closed.get()) return;
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(1500); conn.setReadTimeout(1800);
            conn.setRequestMethod("POST"); conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "image/jpeg");
            conn.setRequestProperty("X-Captured-At", Long.toString(timestamp));
            conn.setFixedLengthStreamingMode(jpeg.length);
            try (OutputStream out = conn.getOutputStream()) {
                if (closed.get()) return;
                out.write(jpeg);
            }
            if (conn.getResponseCode() != 200) throw new IOException();
            handler.post(() -> {
                if (!closed.get()) {
                    lastSuccess = SystemClock.elapsedRealtime();
                    synchronized (this) { if (ready != null) { ready.resolve(null); ready = null; } }
                }
            });
        } catch (Exception e) { fail("教师端连接已断开，画面共享已暂停。"); }
        finally { if (conn != null) conn.disconnect(); request = null; uploading.set(false); }
    }

    void close(String reason) {
        if (!closed.compareAndSet(false, true)) return;
        synchronized (this) { if (ready != null) { ready.reject("CAMERA", reason); ready = null; } }
        handler.post(() -> {
            if (capture != null) capture.close();
            if (device != null) device.close();
            if (reader != null) reader.close();
            HttpURLConnection conn = request;
            if (conn != null) conn.disconnect();
            sender.shutdownNow();
            thread.quitSafely();
        });
    }
}
