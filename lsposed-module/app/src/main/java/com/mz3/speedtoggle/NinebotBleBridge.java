package com.mz3.speedtoggle;

import android.os.Handler;
import android.os.Looper;

import java.lang.ref.WeakReference;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.lang.reflect.Proxy;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CopyOnWriteArrayList;

import de.robv.android.xposed.XC_MethodHook;
import de.robv.android.xposed.XposedBridge;
import de.robv.android.xposed.XposedHelpers;

/**
 * Bridges into Ninebot's active Encryption2 BLE session to read/write DIS register 0xFE.
 *
 * Verified MZ3 30 DIS protocol:
 *  - Board: DIS (sendId = 0x01)
 *  - Register index: 0xFE (RAM 0x20016454, auto-persisted in NVData slot 4)
 *  - Read : cmd=0x01, index=0xFE, receiveCmd=0x04 (or board readRespCmd), data=[0x02]
 *  - Write: cmd=0x02, index=0xFE, receiveCmd=0x05, data=[0x01, 0x5A] (ON) / [0x00, 0x5A] (OFF)
 *
 * Verified NbBluetoothDevice.writeResponse parameter order:
 *  (IBoard board, byte index, byte cmd, byte receiveCmd, byte[] data, int timeoutMs, int retryTimes, Function1 cb)
 */
public final class NinebotBleBridge {
    private static final String TAG = MainHook.TAG;
    private static final byte REG_INDEX = (byte) 0xFE;
    private static final byte CMD_READ = 0x01;
    private static final byte CMD_WRITE = 0x02;
    private static final byte CMD_WRITE_NR = 0x03;
    private static final byte DEFAULT_READ_RESP_CMD = 0x04;
    private static final byte WRITE_RESP_CMD = 0x05;
    private static final int UNLOCK_MAGIC = 0x5A01;
    private static final int TIMEOUT_MS = 2500;
    private static final int RETRY_TIMES = 2;

    public interface StateCallback {
        void onResult(boolean unlocked, int rawValue);
        void onError(String message);
    }

    public interface ConnectionStateObserver {
        void onConnectionStateChanged(boolean connected);
    }

    private final ClassLoader classLoader;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final CopyOnWriteArrayList<WeakReference<ConnectionStateObserver>> observers =
            new CopyOnWriteArrayList<>();

    private Class<?> nbClientClass;
    private Class<?> nbDeviceClass;
    private Class<?> nbFrameClass;
    private Class<?> iBoardClass;
    private Class<?> function1Class;
    private Object kotlinUnitInstance;

    private Method getConnectedDeviceMethod;
    private Method isDeviceConnectedMethod;
    private Method isConnectedMethod;
    private Method getBoardByNameMethod;
    private Method getBoardsMethod;
    private Method getCommBoardMethod;
    private Method getReadRespCmdMethod;
    private Method writeResponseMethod;
    private Method writeNoRespMethod;
    private Method frameGetDataMethod;
    private Field frameDataField;

    private volatile WeakReference<Object> capturedDeviceRef = new WeakReference<>(null);
    private volatile String discoverySource = "uninitialized";
    private volatile boolean connectionListenerRegistered = false;

    private NinebotBleBridge(ClassLoader classLoader) {
        this.classLoader = classLoader;
    }

    public static NinebotBleBridge init(ClassLoader cl) {
        NinebotBleBridge bridge = new NinebotBleBridge(cl);
        bridge.discover();
        return bridge;
    }

    public String getDiagnostics() {
        return "src=" + discoverySource
                + ", devCls=" + (nbDeviceClass != null ? nbDeviceClass.getName() : "null")
                + ", wrResp=" + (writeResponseMethod != null ? writeResponseMethod.getName() : "null")
                + ", bleConnected=" + isBluetoothConnected();
    }

    public void addConnectionObserver(ConnectionStateObserver observer) {
        if (observer == null) return;
        for (WeakReference<ConnectionStateObserver> ref : observers) {
            if (ref.get() == observer) return;
        }
        observers.add(new WeakReference<>(observer));
        ensureConnectionListenerRegistered();
    }

    private void notifyConnectionObservers() {
        boolean connected = isBluetoothConnected();
        mainHandler.post(() -> {
            for (WeakReference<ConnectionStateObserver> ref : observers) {
                ConnectionStateObserver obs = ref.get();
                if (obs == null) {
                    observers.remove(ref);
                } else {
                    try {
                        obs.onConnectionStateChanged(connected);
                    } catch (Throwable ignored) {
                    }
                }
            }
        });
    }

    private void discover() {
        function1Class = XposedHelpers.findClassIfExists("kotlin.jvm.functions.Function1", classLoader);
        Class<?> unitCls = XposedHelpers.findClassIfExists("kotlin.Unit", classLoader);
        if (unitCls != null) {
            try {
                kotlinUnitInstance = unitCls.getField("INSTANCE").get(null);
            } catch (Throwable ignored) {
            }
        }

        nbClientClass = XposedHelpers.findClassIfExists(
                "cn.ninebot.library.nbbluetooth.NbBluetoothClient", classLoader);
        nbDeviceClass = XposedHelpers.findClassIfExists(
                "cn.ninebot.library.nbbluetooth.NbBluetoothDevice", classLoader);
        nbFrameClass = XposedHelpers.findClassIfExists(
                "cn.ninebot.library.nbbluetooth.command.NbFrame", classLoader);
        iBoardClass = XposedHelpers.findClassIfExists(
                "cn.ninebot.library.nbbluetooth.board.IBoard", classLoader);

        if (nbDeviceClass != null) {
            discoverySource = "direct";
        } else {
            discoverViaBleModule();
        }

        if (nbDeviceClass != null) {
            resolveDeviceMethods();
            installDeviceCaptureHooks();
        }
        if (nbFrameClass != null) {
            resolveFrameAccessors();
        }
        if (nbClientClass != null) {
            resolveClientMethods();
            ensureConnectionListenerRegistered();
        }
    }

    private void discoverViaBleModule() {
        Class<?> bleModuleCls = XposedHelpers.findClassIfExists(
                "cn.ninebot.react.modules.BleModule", classLoader);
        if (bleModuleCls == null) {
            discoverySource = "missing_BleModule";
            return;
        }
        for (Method m : bleModuleCls.getDeclaredMethods()) {
            Class<?>[] p = m.getParameterTypes();
            if ("onResponse".equals(m.getName()) && p.length == 2
                    && !p[0].isPrimitive() && !p[1].isPrimitive()) {
                nbDeviceClass = p[0];
                nbFrameClass = p[1];
                discoverySource = "BleModule.onResponse";
                break;
            }
            if ("isIAPModeDisconnect".equals(m.getName()) && p.length == 1
                    && !p[0].isPrimitive()) {
                nbDeviceClass = p[0];
                discoverySource = "BleModule.isIAPModeDisconnect";
            }
            if ("handleWriteResponse".equals(m.getName()) && p.length == 3
                    && p[1] == String.class) {
                nbFrameClass = p[0];
            }
        }
    }

    private void resolveClientMethods() {
        for (Method m : nbClientClass.getDeclaredMethods()) {
            if (Modifier.isStatic(m.getModifiers())) continue;
            Class<?>[] p = m.getParameterTypes();
            if (p.length == 0 && nbDeviceClass != null && m.getReturnType().isAssignableFrom(nbDeviceClass)) {
                if ("getConnectedDevice".equals(m.getName()) || getConnectedDeviceMethod == null) {
                    m.setAccessible(true);
                    getConnectedDeviceMethod = m;
                }
            }
            if ("isDeviceConnected".equals(m.getName()) && p.length == 1
                    && nbDeviceClass != null && p[0].isAssignableFrom(nbDeviceClass)
                    && m.getReturnType() == boolean.class) {
                m.setAccessible(true);
                isDeviceConnectedMethod = m;
            }
        }
    }

    private void ensureConnectionListenerRegistered() {
        if (connectionListenerRegistered || nbClientClass == null) return;
        try {
            Class<?> listenerCls = XposedHelpers.findClassIfExists(
                    "cn.ninebot.library.nbbluetooth.IBluetoothClient$NbConnectionListener",
                    classLoader
            );
            if (listenerCls == null) return;
            Object client = findSingletonInstance(nbClientClass);
            if (client == null) return;
            Method addListener = XposedHelpers.findMethodExactIfExists(
                    nbClientClass, "addConnectionListener", listenerCls);
            if (addListener == null) return;

            Object proxy = Proxy.newProxyInstance(
                    classLoader,
                    new Class<?>[]{listenerCls},
                    (p, method, args) -> {
                        String name = method.getName();
                        if ("onConnectionStateChanged".equals(name)
                                || "onPrepareSuccess".equals(name)
                                || "onPrepareFailed".equals(name)
                                || "onConnectTimeout".equals(name)) {
                            XposedBridge.log(TAG + "NbConnectionListener event: " + name);
                            mainHandler.postDelayed(this::notifyConnectionObservers, 300L);
                            mainHandler.postDelayed(this::notifyConnectionObservers, 1200L);
                        }
                        if ("toString".equals(name)) return "MZ3ConnectionListener";
                        if ("hashCode".equals(name)) return System.identityHashCode(p);
                        if ("equals".equals(name)) return p == (args != null ? args[0] : null);
                        return null;
                    }
            );
            addListener.invoke(client, proxy);
            connectionListenerRegistered = true;
            XposedBridge.log(TAG + "Registered NbConnectionListener");
        } catch (Throwable t) {
            XposedBridge.log(TAG + "addConnectionListener failed: " + t);
        }
    }

    private void resolveDeviceMethods() {
        for (Method m : nbDeviceClass.getDeclaredMethods()) {
            if (Modifier.isStatic(m.getModifiers())) continue;
            Class<?>[] p = m.getParameterTypes();
            Class<?> ret = m.getReturnType();

            if ("isConnected".equals(m.getName()) && p.length == 0 && ret == boolean.class) {
                m.setAccessible(true);
                isConnectedMethod = m;
            }

            if (p.length == 8
                    && !p[0].isPrimitive()
                    && p[1] == byte.class && p[2] == byte.class && p[3] == byte.class
                    && p[4] == byte[].class
                    && p[5] == int.class && p[6] == int.class
                    && (function1Class != null && p[7].isAssignableFrom(function1Class))
                    && ret == void.class) {
                m.setAccessible(true);
                writeResponseMethod = m;
                if (iBoardClass == null) {
                    iBoardClass = p[0];
                }
            }

            if (p.length == 4
                    && !p[0].isPrimitive() && p[0] != String.class
                    && p[1] == byte.class && p[2] == byte.class
                    && p[3] == byte[].class
                    && ret == void.class) {
                m.setAccessible(true);
                writeNoRespMethod = m;
                if (iBoardClass == null) {
                    iBoardClass = p[0];
                }
            }
        }

        if (iBoardClass != null) {
            for (Method m : nbDeviceClass.getDeclaredMethods()) {
                if (Modifier.isStatic(m.getModifiers())) continue;
                Class<?>[] p = m.getParameterTypes();
                Class<?> ret = m.getReturnType();
                if (p.length == 1 && p[0] == String.class && iBoardClass.isAssignableFrom(ret)) {
                    m.setAccessible(true);
                    getBoardByNameMethod = m;
                } else if (p.length == 0 && iBoardClass.isAssignableFrom(ret)) {
                    if ("getCommBoard".equals(m.getName()) || getCommBoardMethod == null) {
                        m.setAccessible(true);
                        getCommBoardMethod = m;
                    }
                } else if (p.length == 0 && List.class.isAssignableFrom(ret)
                        && ("getBoards".equals(m.getName()) || getBoardsMethod == null)) {
                    m.setAccessible(true);
                    getBoardsMethod = m;
                } else if (p.length == 1 && iBoardClass.isAssignableFrom(p[0]) && ret == byte.class) {
                    m.setAccessible(true);
                    getReadRespCmdMethod = m;
                }
            }
        }
    }

    private void resolveFrameAccessors() {
        for (Method m : nbFrameClass.getDeclaredMethods()) {
            if (!Modifier.isStatic(m.getModifiers())
                    && m.getParameterTypes().length == 0
                    && m.getReturnType() == byte[].class) {
                m.setAccessible(true);
                frameGetDataMethod = m;
                break;
            }
        }
        for (Field f : nbFrameClass.getDeclaredFields()) {
            if (!Modifier.isStatic(f.getModifiers()) && f.getType() == byte[].class) {
                f.setAccessible(true);
                frameDataField = f;
                break;
            }
        }
    }

    private void installDeviceCaptureHooks() {
        try {
            for (Method m : nbDeviceClass.getDeclaredMethods()) {
                Class<?>[] p = m.getParameterTypes();
                boolean isTrafficMethod = (p.length == 2 && p[0] == byte[].class && p[1] == boolean.class)
                        || "sendCommand".equals(m.getName());
                if (isTrafficMethod && !Modifier.isAbstract(m.getModifiers())) {
                    XposedBridge.hookMethod(m, new XC_MethodHook() {
                        @Override
                        protected void beforeHookedMethod(MethodHookParam param) {
                            if (param.thisObject != null) {
                                capturedDeviceRef = new WeakReference<>(param.thisObject);
                            }
                        }
                    });
                }
            }
        } catch (Throwable t) {
            XposedBridge.log(TAG + "Device capture hook error: " + t);
        }
    }

    public boolean isBluetoothConnected() {
        return resolveConnectedDevice() != null;
    }

    public Object resolveConnectedDevice() {
        if (nbClientClass != null && getConnectedDeviceMethod != null) {
            try {
                Object client = findSingletonInstance(nbClientClass);
                if (client != null) {
                    Object dev = getConnectedDeviceMethod.invoke(client);
                    if (dev != null && checkConnected(client, dev)) {
                        capturedDeviceRef = new WeakReference<>(dev);
                        return dev;
                    }
                    return null;
                }
            } catch (Throwable ignored) {
            }
        }
        Object captured = capturedDeviceRef.get();
        if (captured != null && checkConnected(null, captured)) {
            return captured;
        }
        return null;
    }

    private boolean checkConnected(Object client, Object device) {
        try {
            if (isConnectedMethod != null) {
                Object r = isConnectedMethod.invoke(device);
                if (r instanceof Boolean) {
                    return (Boolean) r;
                }
            }
            if (client != null && isDeviceConnectedMethod != null) {
                Object r = isDeviceConnectedMethod.invoke(client, device);
                if (r instanceof Boolean) {
                    return (Boolean) r;
                }
            }
        } catch (Throwable ignored) {
        }
        return false;
    }

    private static Object findSingletonInstance(Class<?> cls) {
        try {
            Field f = cls.getDeclaredField("INSTANCE");
            f.setAccessible(true);
            return f.get(null);
        } catch (Throwable ignored) {
        }
        for (Field f : cls.getDeclaredFields()) {
            if (Modifier.isStatic(f.getModifiers()) && f.getType() == cls) {
                try {
                    f.setAccessible(true);
                    Object v = f.get(null);
                    if (v != null) return v;
                } catch (Throwable ignored) {
                }
            }
        }
        return null;
    }

    private Object resolveDisBoard(Object device) {
        if (getBoardByNameMethod != null) {
            try {
                Object board = getBoardByNameMethod.invoke(device, "DIS");
                if (board != null) return board;
            } catch (Throwable ignored) {
            }
        }
        if (getBoardsMethod != null) {
            try {
                Object listObj = getBoardsMethod.invoke(device);
                if (listObj instanceof List<?>) {
                    for (Object b : (List<?>) listObj) {
                        if (b != null && isDisBoard(b)) return b;
                    }
                }
            } catch (Throwable ignored) {
            }
        }
        if (getCommBoardMethod != null) {
            try {
                return getCommBoardMethod.invoke(device);
            } catch (Throwable ignored) {
            }
        }
        return null;
    }

    private static boolean isDisBoard(Object board) {
        try {
            for (Method m : board.getClass().getMethods()) {
                if (m.getParameterTypes().length != 0) continue;
                if ("id".equals(m.getName()) && m.getReturnType() == String.class) {
                    if ("DIS".equalsIgnoreCase(String.valueOf(m.invoke(board)))) return true;
                }
                if ("sendId".equals(m.getName())
                        && (m.getReturnType() == Byte.class || m.getReturnType() == byte.class)) {
                    Object v = m.invoke(board);
                    if (v instanceof Byte && ((Byte) v) == 0x01) return true;
                }
            }
        } catch (Throwable ignored) {
        }
        return false;
    }

    private byte resolveReadRespCmd(Object device, Object disBoard) {
        if (getReadRespCmdMethod != null) {
            try {
                Object v = getReadRespCmdMethod.invoke(device, disBoard);
                if (v instanceof Byte) return (Byte) v;
            } catch (Throwable ignored) {
            }
        }
        return DEFAULT_READ_RESP_CMD;
    }

    public void readSpeedUnlockState(StateCallback callback) {
        Object device = resolveConnectedDevice();
        if (device == null) {
            postError(callback, "蓝牙未连接");
            return;
        }
        if (writeResponseMethod == null || function1Class == null) {
            postError(callback, "BLE 通道未就绪");
            return;
        }
        Object disBoard = resolveDisBoard(device);
        if (disBoard == null) {
            postError(callback, "未找到 DIS 仪表板");
            return;
        }
        byte readRespCmd = resolveReadRespCmd(device, disBoard);
        Object fn1 = createFrameProxy(frame -> {
            if (frame == null) {
                postError(callback, "读取 DIS[0xFE] 超时");
                return;
            }
            byte[] data = extractFrameData(frame);
            if (data == null || data.length < 2) {
                postError(callback, "DIS[0xFE] 应答数据长度异常");
                return;
            }
            int val = (data[0] & 0xFF) | ((data[1] & 0xFF) << 8);
            XposedBridge.log(String.format(Locale.US,
                    TAG + "read DIS[0xFE] = 0x%04X (unlocked=%s)", val, val == UNLOCK_MAGIC));
            postResult(callback, val == UNLOCK_MAGIC, val);
        });

        try {
            writeResponseMethod.invoke(
                    device,
                    disBoard,
                    REG_INDEX,
                    CMD_READ,
                    readRespCmd,
                    new byte[]{0x02},
                    TIMEOUT_MS,
                    RETRY_TIMES,
                    fn1
            );
        } catch (Throwable t) {
            XposedBridge.log(TAG + "readSpeedUnlockState failed: " + t);
            postError(callback, "读取请求失败：" + t.getMessage());
        }
    }

    public void writeSpeedUnlockState(boolean enable, StateCallback callback) {
        Object device = resolveConnectedDevice();
        if (device == null) {
            postError(callback, "蓝牙未连接");
            return;
        }
        if (writeResponseMethod == null || function1Class == null) {
            postError(callback, "BLE 通道未就绪");
            return;
        }
        Object disBoard = resolveDisBoard(device);
        if (disBoard == null) {
            postError(callback, "未找到 DIS 仪表板");
            return;
        }

        byte[] payload = enable ? new byte[]{0x01, 0x5A} : new byte[]{0x00, 0x5A};
        XposedBridge.log(TAG + "write DIS[0xFE] -> " + (enable ? "0x5A01 (ON)" : "0x5A00 (OFF)"));
        Object fn1 = createFrameProxy(frame -> mainHandler.postDelayed(() -> readSpeedUnlockState(new StateCallback() {
            @Override
            public void onResult(boolean unlocked, int rawValue) {
                if (unlocked == enable) {
                    postResult(callback, unlocked, rawValue);
                } else {
                    postError(callback, String.format(Locale.US,
                            "设置未生效（回读 0x%04X），请确认已刷入开关版 DIS 固件", rawValue));
                }
            }

            @Override
            public void onError(String message) {
                postError(callback, "回读校验失败：" + message);
            }
        }), 250L));

        try {
            writeResponseMethod.invoke(
                    device,
                    disBoard,
                    REG_INDEX,
                    CMD_WRITE,
                    WRITE_RESP_CMD,
                    payload,
                    TIMEOUT_MS,
                    RETRY_TIMES,
                    fn1
            );
        } catch (Throwable t) {
            if (writeNoRespMethod != null) {
                try {
                    writeNoRespMethod.invoke(device, disBoard, REG_INDEX, CMD_WRITE_NR, payload);
                    mainHandler.postDelayed(() -> readSpeedUnlockState(callback), 300L);
                    return;
                } catch (Throwable ignored) {
                }
            }
            XposedBridge.log(TAG + "writeSpeedUnlockState failed: " + t);
            postError(callback, "写入失败：" + t.getMessage());
        }
    }

    private interface FrameConsumer {
        void accept(Object frame);
    }

    private Object createFrameProxy(FrameConsumer consumer) {
        return Proxy.newProxyInstance(
                classLoader,
                new Class<?>[]{function1Class},
                (proxy, method, args) -> {
                    if ("invoke".equals(method.getName())) {
                        try {
                            Object frame = (args != null && args.length > 0) ? args[0] : null;
                            consumer.accept(frame);
                        } catch (Throwable t) {
                            XposedBridge.log(TAG + "Callback exception: " + t);
                        }
                        return kotlinUnitInstance;
                    }
                    if ("toString".equals(method.getName())) return "MZ3SpeedToggleCallback";
                    if ("hashCode".equals(method.getName())) return System.identityHashCode(proxy);
                    if ("equals".equals(method.getName())) return proxy == (args != null ? args[0] : null);
                    return null;
                }
        );
    }

    private byte[] extractFrameData(Object frame) {
        try {
            if (frameGetDataMethod != null) {
                Object res = frameGetDataMethod.invoke(frame);
                if (res instanceof byte[]) return (byte[]) res;
            }
            if (frameDataField != null) {
                Object res = frameDataField.get(frame);
                if (res instanceof byte[]) return (byte[]) res;
            }
            for (Field f : frame.getClass().getDeclaredFields()) {
                if (f.getType() == byte[].class) {
                    f.setAccessible(true);
                    Object res = f.get(frame);
                    if (res instanceof byte[]) return (byte[]) res;
                }
            }
        } catch (Throwable t) {
            XposedBridge.log(TAG + "extractFrameData error: " + t);
        }
        return null;
    }

    private void postResult(StateCallback cb, boolean unlocked, int rawValue) {
        mainHandler.post(() -> {
            try {
                cb.onResult(unlocked, rawValue);
            } catch (Throwable t) {
                XposedBridge.log(TAG + "onResult handler error: " + t);
            }
        });
    }

    private void postError(StateCallback cb, String msg) {
        mainHandler.post(() -> {
            try {
                cb.onError(msg);
            } catch (Throwable t) {
                XposedBridge.log(TAG + "onError handler error: " + t);
            }
        });
    }
}
