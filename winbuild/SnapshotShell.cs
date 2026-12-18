using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

// Windows' native shell progress dialog, used by the quick snapshot entry.
[ComImport, Guid("EBBC7C04-315E-11D2-B62F-006097DF5BD4"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IProgressDialog {
    [PreserveSig] int StartProgressDialog(IntPtr hwndParent, IntPtr punkEnableModless, uint dwFlags, IntPtr pvReserved);
    [PreserveSig] int StopProgressDialog();
    [PreserveSig] int SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
    [PreserveSig] int SetAnimation(IntPtr hInstance, uint resourceId);
    [PreserveSig] int HasUserCancelled();
    [PreserveSig] int SetProgress(uint completed, uint total);
    [PreserveSig] int SetProgress64(ulong completed, ulong total);
    [PreserveSig] int SetLine(uint lineNumber, [MarshalAs(UnmanagedType.LPWStr)] string text,
                              [MarshalAs(UnmanagedType.Bool)] bool compactPath,
                              [MarshalAs(UnmanagedType.LPWStr)] string extension);
    [PreserveSig] int SetCancelMsg([MarshalAs(UnmanagedType.LPWStr)] string message, IntPtr reserved);
    [PreserveSig] int Timer(uint timerAction, IntPtr reserved);
}

static class Native {
    [DllImport("user32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    public static extern IntPtr CreateWindowExW(uint exStyle, string className, string windowName,
        uint style, int x, int y, int width, int height, IntPtr parent, IntPtr menu,
        IntPtr instance, IntPtr param);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode)]
    public static extern IntPtr GetModuleHandleW(string name);
    [DllImport("user32.dll")] public static extern bool DestroyWindow(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hwnd, IntPtr after,
        int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hwnd, int command);
    [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr hwnd, int index);
    [DllImport("user32.dll")] public static extern int SetWindowLong(IntPtr hwnd, int index, int value);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern IntPtr FindWindowW(string className, string title);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int MessageBoxW(IntPtr owner, string text, string title, uint type);
    [DllImport("ole32.dll")] public static extern int OleInitialize(IntPtr reserved);
    [DllImport("ole32.dll")] public static extern void OleUninitialize();

    public static IntPtr Owner() {
        return CreateWindowExW(0x80u, "STATIC", "", 0x80000000u, 0, 0, 0, 0,
            IntPtr.Zero, IntPtr.Zero, GetModuleHandleW(null), IntPtr.Zero);
    }

    public static void Message(IntPtr owner, string text, string title, uint flag) {
        MessageBoxW(owner, text, title, flag | 0x00040000u);
    }
}

sealed class SnapshotApp {
    readonly string source;
    readonly IntPtr owner;
    readonly ApplicationContext context;
    readonly Queue<string> lines = new Queue<string>();
    readonly object gate = new object();
    readonly JavaScriptSerializer json = new JavaScriptSerializer();
    IProgressDialog dialog;
    Process worker;
    System.Windows.Forms.Timer timer;
    bool started;
    bool finished;
    bool shown;
    bool seenDialog;
    bool outputClosed;
    bool cancelSent;
    string resultText;
    int exitCode = 1;

    public SnapshotApp(string source, IntPtr owner, ApplicationContext context) {
        this.source = source;
        this.owner = owner;
        this.context = context;
        try {
            Start();
            started = true;
        } catch (Exception ex) {
            Native.Message(owner, "无法启动快照：" + ex.Message, "TraceFS 快照", 0x10);
            exitCode = 1;
        }
    }

    public bool Started { get { return started; } }
    public int ExitCode { get { return exitCode; } }

    void Start() {
        Type type = Type.GetTypeFromCLSID(new Guid("F8383852-FCD3-11D1-A6B9-006097DF5BD4"));
        if (type == null) throw new InvalidOperationException("系统缺少原生进度对话框");
        dialog = (IProgressDialog)Activator.CreateInstance(type);
        if (dialog.StartProgressDialog(owner, IntPtr.Zero, 0, IntPtr.Zero) < 0)
            throw new InvalidOperationException("无法显示系统进度对话框");
        dialog.SetTitle("TraceFS 快照");
        dialog.SetLine(1, "正在建立快照", true, null);
        dialog.SetLine(2, "正在准备…", true, null);
        dialog.SetCancelMsg("正在取消，请稍候…", IntPtr.Zero);
        dialog.SetProgress64(0, 0);

        string exe = Application.ExecutablePath;
        string workerPath = Path.Combine(Path.GetDirectoryName(exe), "TraceFS-Snapshot-Worker.exe");
        if (!File.Exists(workerPath)) throw new FileNotFoundException("找不到同目录的 TraceFS-Snapshot-Worker.exe");
        var info = new ProcessStartInfo(workerPath,
            "\"" + source.Replace("\"", "\\\"") + "\" --worker") {
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
            WindowStyle = ProcessWindowStyle.Hidden,
            WorkingDirectory = Path.GetDirectoryName(workerPath)
        };
        worker = new Process { StartInfo = info, EnableRaisingEvents = true };
        worker.OutputDataReceived += OnOutput;
        worker.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e) { };
        worker.Start();
        worker.BeginOutputReadLine();
        worker.BeginErrorReadLine();

        timer = new System.Windows.Forms.Timer { Interval = 80 };
        timer.Tick += OnTick;
        timer.Start();
        RaiseDialog();
    }

    void OnOutput(object sender, DataReceivedEventArgs e) {
        lock (gate) {
            if (e.Data == null) outputClosed = true;
            else lines.Enqueue(e.Data);
        }
    }

    void OnTick(object sender, EventArgs e) {
        RaiseDialog();
        var batch = new List<string>();
        bool closed;
        lock (gate) {
            while (lines.Count > 0) batch.Add(lines.Dequeue());
            closed = outputClosed;
        }
        foreach (string line in batch) {
            try { Handle(line); }
            catch (Exception) { }
        }
        bool cancelled = false;
        try { if (dialog != null) cancelled = dialog.HasUserCancelled() != 0; } catch (Exception) { }
        bool gone = seenDialog && Native.FindWindowW(null, "TraceFS 快照") == IntPtr.Zero;
        if ((cancelled || gone) && !finished && !cancelSent) {
            cancelSent = true;
            try {
                worker.StandardInput.WriteLine("cancel");
                worker.StandardInput.Flush();
            } catch (Exception) { }
            try { dialog.SetLine(2, "正在取消，请稍候…", true, null); } catch (Exception) { }
        }
        if (finished) {
            Finish();
            return;
        }
        if (closed) {
            resultText = "快照进程意外退出。";
            exitCode = 1;
            Finish();
        }
    }

    void Handle(string line) {
        var data = json.Deserialize<Dictionary<string, object>>(line);
        if (data == null) return;
        string kind = Convert.ToString(data["event"]);
        if (kind == "progress") {
            string message = Convert.ToString(data["message"]);
            ulong done = Convert.ToUInt64(data["done"]);
            ulong total = Convert.ToUInt64(data["total"]);
            dialog.SetLine(2, message, true, null);
            dialog.SetProgress64(done, total);
        } else if (kind == "success") {
            resultText = Convert.ToString(data["message"]);
            exitCode = 0;
            finished = true;
        } else if (kind == "error") {
            resultText = Convert.ToString(data["message"]);
            exitCode = data.ContainsKey("exit_code") ? Convert.ToInt32(data["exit_code"]) : 1;
            finished = true;
        }
    }

    void RaiseDialog() {
        IntPtr hwnd = Native.FindWindowW(null, "TraceFS 快照");
        if (hwnd == IntPtr.Zero) return;
        seenDialog = true;
        int style = Native.GetWindowLong(hwnd, -20);
        if ((style & 0x80) == 0) {
            Native.SetWindowLong(hwnd, -20, (style & ~0x40000) | 0x80);
            Native.SetWindowPos(hwnd, IntPtr.Zero, 0, 0, 0, 0,
                0x0001u | 0x0002u | 0x0020u | 0x0040u);
        }
        Native.SetWindowPos(hwnd, new IntPtr(-1), 0, 0, 0, 0, 0x0001u | 0x0002u | 0x0040u);
        Native.SetForegroundWindow(hwnd);
    }

    void Finish() {
        if (shown) return;
        shown = true;
        finished = true;
        if (timer != null) timer.Stop();
        if (dialog != null) {
            try { dialog.StopProgressDialog(); } catch (Exception) { }
        }
        IntPtr progress = Native.FindWindowW(null, "TraceFS 快照");
        if (progress != IntPtr.Zero) Native.ShowWindow(progress, 0);
        if (worker != null) {
            try { worker.StandardInput.Close(); } catch (Exception) { }
            try { if (!worker.HasExited) worker.WaitForExit(3000); } catch (Exception) { }
        }
        uint flag = exitCode == 0 ? 0x40u : (exitCode == 3 ? 0x30u : 0x10u);
        Native.Message(owner, resultText ?? "快照没有返回结果。", "TraceFS 快照", flag);
        context.ExitThread();
    }

    public void Cleanup() {
        if (timer != null) { timer.Stop(); timer.Dispose(); }
        if (dialog != null) {
            try { dialog.StopProgressDialog(); } catch (Exception) { }
            try { Marshal.ReleaseComObject(dialog); } catch (Exception) { }
            dialog = null;
        }
        if (worker != null) {
            try { if (!worker.HasExited) worker.Kill(); } catch (Exception) { }
            try { worker.Dispose(); } catch (Exception) { }
            worker = null;
        }
        if (owner != IntPtr.Zero) Native.DestroyWindow(owner);
    }
}

static class Menu {
    const string KeyPath = @"Software\Classes\Directory\shell\TraceFS.Snapshot";
    public static int Run(bool remove, bool quiet, IntPtr owner) {
        try {
            string exe = Application.ExecutablePath;
            string main = Path.Combine(Path.GetDirectoryName(exe), "TraceFS.exe");
            if (remove) {
                Registry.CurrentUser.DeleteSubKeyTree(KeyPath, false);
            } else {
                if (!File.Exists(main)) throw new FileNotFoundException("找不到同目录的 TraceFS.exe");
                using (var key = Registry.CurrentUser.CreateSubKey(KeyPath)) {
                    key.SetValue("", "用 TraceFS 建立快照");
                    key.SetValue("Icon", main + ",0");
                    using (var command = key.CreateSubKey("Command"))
                        command.SetValue("", "\"" + exe + "\" \"%1\"");
                }
            }
            if (!quiet) Native.Message(owner, remove ? "已移除 TraceFS 右键菜单" :
                "已注册资源管理器右键菜单：用 TraceFS 建立快照", "TraceFS", 0x40);
            return 0;
        } catch (Exception ex) {
            if (!quiet) Native.Message(owner, "右键菜单操作失败：" + ex.Message, "TraceFS", 0x10);
            return 1;
        }
    }
}

static class Program {
    [STAThread]
    static int Main(string[] args) {
        bool quiet = Array.IndexOf(args, "--quiet") >= 0;
        bool register = Array.IndexOf(args, "--register") >= 0;
        bool unregister = Array.IndexOf(args, "--unregister") >= 0;
        IntPtr owner = Native.Owner();
        if (register || unregister) return Menu.Run(unregister, quiet, owner);
        if (args.Length == 0 || args[0].StartsWith("--")) {
            Native.Message(owner, "请通过资源管理器右键文件夹，或先运行 --register 注册菜单。",
                "TraceFS", 0x40);
            return 1;
        }
        int init = Native.OleInitialize(IntPtr.Zero);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        var context = new ApplicationContext();
        var app = new SnapshotApp(args[0], owner, context);
        int code = app.ExitCode;
        if (app.Started) {
            Application.Run(context);
            code = app.ExitCode;
        }
        app.Cleanup();
        if (init == 0 || init == 1) Native.OleUninitialize();
        return code;
    }
}
