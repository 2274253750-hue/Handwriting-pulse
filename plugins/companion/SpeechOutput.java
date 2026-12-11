package app.inkpulse.companion;

import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.speech.tts.*;
import com.facebook.react.bridge.Promise;
import java.util.*;

/** Speak only through an installed Chinese voice. Never send a student's words to a remote engine. */
final class SpeechOutput {
    interface Finished { void send(String reason); }
    private final Context context;
    private final Finished finished;
    private final Handler main = new Handler(Looper.getMainLooper());
    private TextToSpeech engine;
    private boolean initialized;
    private Promise pending;
    private String current, text;
    private long generation;
    SpeechOutput(Context context, Finished finished) { this.context = context; this.finished = finished; }

    void say(String message, Promise promise) {
        stop();
        if (message == null || message.trim().isEmpty()) { promise.reject("SPEECH", "没有可朗读的文字。"); return; }
        text = message;
        current = UUID.randomUUID().toString(); pending = promise;
        String id = current;
        main.postDelayed(() -> {
            if (id.equals(current) && pending != null) finish(id, "error", "朗读服务暂未响应，请检查中文语音设置。");
        }, 10000);
        if (engine == null) {
            long run = ++generation;
            engine = new TextToSpeech(context, status -> main.post(() -> initialize(status, run)));
        } else if (initialized) speakNow();
    }

    private void initialize(int result, long run) {
        if (run != generation || engine == null) return;
        if (result != TextToSpeech.SUCCESS) {
            finish(current, "error", "此设备的朗读服务暂不可用。");
            release();
            return;
        }
        initialized = true;
        engine.setOnUtteranceProgressListener(new UtteranceProgressListener() {
            @Override public void onStart(String id) { main.post(() -> {
                if (id.equals(current) && pending != null) { pending.resolve(null); pending = null; }
            }); }
            @Override public void onDone(String id) { main.post(() -> finish(id, "done", null)); }
            @Override public void onError(String id) { main.post(() -> finish(id, "error", "中文朗读未完成。")); }
            @Override public void onStop(String id, boolean interrupted) { main.post(() -> finish(id, "stopped", "朗读已停止。")); }
        });
        if (pending != null) speakNow();
    }

    private void speakNow() {
        Set<Voice> voices = engine.getVoices();
        Voice best = null;
        if (voices != null) for (Voice voice : voices) {
            String lang = voice.getLocale().getLanguage();
            if (!("zh".equals(lang) || "zho".equals(lang) || "chi".equals(lang)) || voice.isNetworkConnectionRequired() ||
                    (voice.getFeatures() != null && voice.getFeatures().contains(TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED))) continue;
            if (best == null || "CN".equals(voice.getLocale().getCountry())) best = voice;
            if ("CN".equals(voice.getLocale().getCountry())) break;
        }
        boolean selected = best != null && engine.setVoice(best) == TextToSpeech.SUCCESS;
        // ColorOS's preinstalled offline Breeno service can expose its default
        // Chinese speaker without implementing standard per-voice selection.
        if (!selected && "com.oplus.ttsaccessibilityengine".equals(engine.getDefaultEngine())) {
            selected = engine.setLanguage(Locale.SIMPLIFIED_CHINESE) >= TextToSpeech.LANG_AVAILABLE;
        }
        android.os.Bundle opts = new android.os.Bundle();
        opts.putString(TextToSpeech.Engine.KEY_FEATURE_EMBEDDED_SYNTHESIS, "true");
        if (!selected) {
            finish(current, "error", "没有可用的本地中文语音，请在系统语音设置中安装。");
        } else if (engine.speak(text, TextToSpeech.QUEUE_FLUSH, opts, current) != TextToSpeech.SUCCESS) {
            finish(current, "error", "中文朗读未能启动。");
        }
    }

    private void finish(String id, String reason, String error) {
        if (id == null || !id.equals(current)) return;
        if (pending != null) {
            if (error != null) pending.reject("SPEECH", error); else pending.resolve(null);
        }
        current = null; pending = null; text = null;
        finished.send(reason);
    }
    void stop() {
        if (engine != null) engine.stop();
        finish(current, "stopped", "朗读已停止。");
    }
    void release() {
        stop();
        generation++;
        if (engine != null) engine.shutdown();
        engine = null; initialized = false;
    }
}
