/* =====================================================================
   reader.js —— 阅读页的"字号 / 背景色"设置

   设计要点：
   1. 不碰后端：纯前端实现，刷新页面也不会丢（存 localStorage）
   2. 样式用 CSS 变量控制：JS 只改一两个变量，样式表负责所有视觉细节，
      这样加主题只需要改 CSS，不用改 JS
   3. 事件委托：只在 document 上挂一个 click 监听，
      靠按钮的 data-* 属性判断该做什么，不为每个按钮单独绑定

   存储的数据结构（localStorage 里存的是 JSON 字符串）：
     { "fontSize": 18, "theme": "sepia" }
   ===================================================================== */
(function () {
    "use strict";

    // localStorage 的键名。加上站名前缀，避免和同域名下别的页面冲突
    var STORAGE_KEY = "mini-reader-settings";

    // 默认值：字号 18px，白色背景
    var DEFAULTS = { fontSize: 18, theme: "light" };

    // 字号范围限制：太小看不清，太大一页放不下几个字
    var MIN_SIZE = 14;
    var MAX_SIZE = 28;
    var STEP = 2;

    /**
     * 读取用户上次的设置。
     * 用 try/catch 包住：localStorage 可能被浏览器禁用，
     * 存的 JSON 也可能被手动改坏，出错时直接用默认值，不能让页面崩掉。
     */
    function loadSettings() {
        try {
            var raw = localStorage.getItem(STORAGE_KEY);
            var saved = raw ? JSON.parse(raw) : {};
            return {
                fontSize: Number(saved.fontSize) || DEFAULTS.fontSize,
                theme: saved.theme || DEFAULTS.theme
            };
        } catch (e) {
            return { fontSize: DEFAULTS.fontSize, theme: DEFAULTS.theme };
        }
    }

    function saveSettings(settings) {
        try {
            localStorage.setItem(STORAGE_KEY, JSON.stringify(settings));
        } catch (e) {
            // 存不了就算了，本次会话内的效果仍然生效
        }
    }

    /**
     * 把设置应用到页面上。
     * - 字号写成 CSS 变量 --reader-font-size，样式表里 .content 会用它
     * - 主题写成 html 的 data-reader-theme 属性，样式表用属性选择器匹配配色
     */
    function applySettings(settings) {
        var root = document.documentElement;

        root.style.setProperty("--reader-font-size", settings.fontSize + "px");
        root.setAttribute("data-reader-theme", settings.theme);

        // 高亮"当前选中"的主题按钮，让用户知道现在是什么配色
        var buttons = document.querySelectorAll("[data-theme]");
        for (var i = 0; i < buttons.length; i++) {
            buttons[i].classList.toggle("active", buttons[i].getAttribute("data-theme") === settings.theme);
        }
    }

    // 页面一加载就恢复上次设置
    var settings = loadSettings();
    applySettings(settings);

    /**
     * 事件委托：只挂一个监听，处理所有工具栏按钮。
     * e.target 是真正被点的元素（可能是按钮里的文字节点），
     * closest 向上找到最近的 button，避免点字上没反应。
     */
    document.addEventListener("click", function (e) {
        var btn = e.target.closest("button[data-font], button[data-theme], #reader-reset");
        if (!btn) return;

        // 情况 1：点了"复位"
        if (btn.id === "reader-reset") {
            settings = { fontSize: DEFAULTS.fontSize, theme: DEFAULTS.theme };
        } else if (btn.hasAttribute("data-font")) {
            // 情况 2：点了 A- / A+
            var delta = Number(btn.getAttribute("data-font")) * STEP;
            settings.fontSize = Math.min(MAX_SIZE, Math.max(MIN_SIZE, settings.fontSize + delta));
        } else {
            // 情况 3：点了某个背景色
            settings.theme = btn.getAttribute("data-theme");
        }

        applySettings(settings);
        saveSettings(settings);
    });
})();
