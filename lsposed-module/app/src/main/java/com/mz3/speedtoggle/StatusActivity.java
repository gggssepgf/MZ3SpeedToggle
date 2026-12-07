package com.mz3.speedtoggle;

import android.app.Activity;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

public final class StatusActivity extends Activity {
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(Color.rgb(16, 18, 24));

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(48, 64, 48, 64);
        scroll.addView(root);

        TextView title = new TextView(this);
        title.setText("MZ3 30 真实车速显示开关");
        title.setTextColor(Color.WHITE);
        title.setTextSize(22);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        root.addView(title);

        TextView body = new TextView(this);
        body.setTextColor(Color.rgb(200, 208, 220));
        body.setTextSize(14);
        body.setLineSpacing(10f, 1.15f);
        body.setPadding(0, 32, 0, 0);
        body.setText(
                "使用步骤：\n\n"
                        + "1. 先使用 NinebotDebug 将 MZ3_30_speed_toggle.bin 刷入 MZ3 30 仪表（DIS）。\n"
                        + "   刷入后默认关闭（原厂 25 km/h 表显）。\n\n"
                        + "2. 在 LSPosed 管理器中启用本模块，并勾选作用域「九号出行 (cn.ninebot.ninebot)」。\n\n"
                        + "3. 强行停止并重新打开九号出行，连接车辆蓝牙后进入任意车辆设置页"
                        + "（如「更多功能」/「实验室」/ 车辆子详情页），顶部会出现「真实车速显示 (MZ3 30)」开关卡片。\n\n"
                        + "4. 拨动开关即通过九号原生 BLE 通道读写 DIS 寄存器 0xFE：\n"
                        + "   • 开启：写入 0x5A01（实时显示真实车速，自动掉电保存）\n"
                        + "   • 关闭：写入 0x5A00（恢复原厂 25 km/h 表显上限）\n\n"
                        + "兼容说明：\n"
                        + "已内置易盾加壳延迟 Hook 与 BleModule 反射回退，适配 6.10.11 与 6.10.14。"
                        + "如需排错，可在 LSPosed 日志中过滤 [MZ3SpeedToggle]。"
        );
        root.addView(body);
        setContentView(scroll);
    }
}
