// Windows x64, .NET Framework 4.8. Installs to a fresh user-selected directory.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

internal static class EditionInstaller
{
    public sealed class Entry {
        public string sha256 { get; set; }
        public long size { get; set; }
    }
    public sealed class Payload {
        public string sha256 { get; set; }
        public long size { get; set; }
        public Dictionary<string, Entry> files { get; set; }
    }
    public sealed class Package {
        public string version { get; set; }
        public string edition { get; set; }
        public Dictionary<string, Payload> payloads { get; set; }
    }

    internal static readonly string[] Desktop = {"Lydian", "Ionian", "Dorian", "Locrian"};
    internal static readonly string[] Agent = {"Lydix", "Ionix", "Dorix", "Locrix"};
    internal static readonly string[] Levels = {"旗舰", "均衡", "轻量", "精简"};
    static readonly string[] Features = {
        "支持视觉检索、智能预热和模型长驻，按显存调整批次。模型下载需满足 CUDA 条件。",
        "视觉模型按需加载，空闲时释放，减少显存占用。模型下载需满足 CUDA 条件。",
        "仅使用已有本地视觉模型，按需单张处理，用完释放。关闭模型下载。",
        "保留文件搜索、快照与追溯。关闭视觉推理、后台预热和模型下载。"
    };
    const string Config = "TraceFS.edition.json";
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    // Load within Main's error boundary, including when the manifest itself is damaged.
    static readonly Lazy<Package> PackageInfo = new Lazy<Package>(ReadPackage);
    internal static Package Spec { get { return PackageInfo.Value; } }
    internal static string[] Choices { get { return Spec.edition == "Auto"
        ? Desktop.Concat(Agent).ToArray() : new[] {Spec.edition}; } }

    static Stream Embedded(string name) {
        var data = Assembly.GetExecutingAssembly().GetManifestResourceStream(name);
        if (data == null) throw new InvalidDataException("安装包缺少内嵌资源。");
        return data;
    }
    static Package ReadPackage() {
        using (var reader = new StreamReader(Embedded("package.json"), Encoding.UTF8)) {
            var data = Json.Deserialize<Package>(reader.ReadToEnd());
            string ed = data.edition;
            if (ed != "Auto" && !Desktop.Contains(ed) && !Agent.Contains(ed))
                throw new InvalidDataException("安装器档位无效。");
            Assembly app = Assembly.GetExecutingAssembly();
            if (app.GetCustomAttribute<AssemblyProductAttribute>().Product != "TraceFS " + ed ||
                app.GetCustomAttribute<AssemblyInformationalVersionAttribute>().InformationalVersion != data.version)
                throw new InvalidDataException("安装器与清单版本不一致。");
            if (data.payloads.Count != (ed == "Auto" ? 2 : 1) ||
                data.payloads.ContainsKey("desktop") != (ed == "Auto" || Desktop.Contains(ed)) ||
                data.payloads.ContainsKey("agent") != (ed == "Auto" || Agent.Contains(ed)))
                throw new InvalidDataException("程序包与安装器类型不一致。");
            return data;
        }
    }
    internal static string Kind(string choice) {
        return Agent.Contains(choice) ? "agent" : "desktop";
    }
    static string[] Family(string choice) {
        return Agent.Contains(choice) ? Agent : Desktop;
    }
    internal static string Recommended(string choice) {
        return Family(choice)[Array.IndexOf(Desktop, EditionHardware.Recommend())];
    }
    static int Rank(string choice) {
        return Array.IndexOf(Family(choice), choice);
    }
    internal static string Effective(string choice) {
        return Family(choice)[Math.Max(Rank(choice), Rank(Recommended(choice)))];
    }
    internal static string Description(string choice) { return Features[Rank(choice)]; }

    internal sealed class Plan {
        internal readonly string Edition;
        internal Plan(string selection) { Edition = selection; }
    }
    internal static Plan Select(string choice, Func<string, bool> confirm) {
        if (!Choices.Contains(choice)) throw new InvalidOperationException("此安装包不包含所选版本。");
        string recommended = Recommended(choice);
        if (choice != recommended) {
            string warning = "本机推荐 " + recommended + "，当前选择 " + choice + "。\n\n"
                + "推荐档位  " + recommended + "\n" + Description(recommended) + "\n\n"
                + "所选档位  " + choice + "\n" + Description(choice) + "\n\n"
                + "安装后按 " + Effective(choice) + " 的能力上限运行，资源紧张时会进一步降低负载。"
                + "\n\n仍要安装 " + choice + " 吗？";
            if (!confirm(warning)) return null;
        }
        return new Plan(choice);
    }

    static bool SafeName(string name) {
        return !String.IsNullOrEmpty(name) && name.IndexOfAny(Path.GetInvalidFileNameChars()) < 0
            && !name.EndsWith(".") && !name.EndsWith(" ")
            && !Regex.IsMatch(name.Split('.')[0].Trim(), @"^(CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³])$",
                              RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
    }
    static void OrdinaryParent(string directory) {
        for (var dir = new DirectoryInfo(directory); dir != null; dir = dir.Parent)
            if (!dir.Exists || (dir.Attributes & FileAttributes.ReparsePoint) != 0)
                throw new IOException("请使用已存在的本地父目录，路径不能经过链接或联接点。");
    }
    static string Destination(string value) {
        string raw = value.Trim().Replace('/', '\\').TrimEnd('\\');
        if (!Regex.IsMatch(raw, @"^[a-zA-Z]:\\") || !raw.Substring(3).Split('\\').All(SafeName))
            throw new IOException("请选择本地绝对路径，末尾应为新的文件夹名称。");
        string path = Path.GetFullPath(raw);
        var drive = new DriveInfo(Path.GetPathRoot(path));
        if (drive.DriveType != DriveType.Fixed && drive.DriveType != DriveType.Removable)
            throw new IOException("请选择本机磁盘上的新文件夹。");
        OrdinaryParent(Path.GetDirectoryName(path));
        if (File.Exists(path) || Directory.Exists(path))
            throw new IOException("目标已存在。为保留原文件，请换用新的文件夹名称。");
        return path;
    }

    static string Hex(byte[] hash) {
        return BitConverter.ToString(hash).Replace("-", "").ToLowerInvariant();
    }
    static void Verify(string kind, string staging, List<string> written, IProgress<int> progress,
                       CancellationToken cancel) {
        Payload manifest = Spec.payloads[kind];
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        string[] programs = kind == "desktop" ?
            new[] {"TraceFS.exe", "TraceFS-Agent.exe", "TraceFS-Snapshot.exe", "TraceFS-Snapshot-Worker.exe"}
            : new[] {"TraceFS-Agent.exe"};
        if (manifest.size > 1073741824 || manifest.files.Count > 256 ||
            !new HashSet<string>(programs).SetEquals(manifest.files.Keys.Where(
                n => n.EndsWith(".exe", StringComparison.OrdinalIgnoreCase))))
            throw new InvalidDataException("安装包清单不完整。");
        using (var resource = Embedded(kind + ".zip")) {
            using (var sha = SHA256.Create())
                if (Hex(sha.ComputeHash(resource)) != manifest.sha256)
                    throw new InvalidDataException("安装包校验失败，请重新获取安装文件。");
            resource.Position = 0;
            cancel.ThrowIfCancellationRequested();
            if (progress != null) progress.Report(10);
            using (var zip = new ZipArchive(resource, ZipArchiveMode.Read, true, Encoding.UTF8)) {
                byte[] buffer = new byte[131072];
                long done = 0;
                int last = 10;
                foreach (var entry in zip.Entries) {
                    string name = entry.FullName;
                    Entry meta;
                    if (!SafeName(name) || name.Equals(Config, StringComparison.OrdinalIgnoreCase)
                            || !names.Add(name) || !manifest.files.TryGetValue(name, out meta)
                            || entry.Length != meta.size || entry.Length > manifest.size - done)
                        throw new InvalidDataException("安装包包含不安全或重复的文件名。");
                    string path = staging == null ? null : Path.Combine(staging, name);
                    using (Stream input = entry.Open())
                    using (var sha = SHA256.Create())
                    using (var file = path == null ? null : new FileStream(path, FileMode.CreateNew, FileAccess.Write)) {
                        if (path != null) written.Add(path);
                        long size = 0;
                        int n;
                        while ((n = input.Read(buffer, 0, buffer.Length)) != 0) {
                            cancel.ThrowIfCancellationRequested();
                            if ((size += n) > meta.size) throw new InvalidDataException("文件长度异常。");
                            sha.TransformBlock(buffer, 0, n, null, 0);
                            if (file != null) file.Write(buffer, 0, n);
                            done += n;
                            int step = 10 + (int)(done * 87 / Math.Max(1, manifest.size));
                            if (progress != null && step != last) { progress.Report(step); last = step; }
                        }
                        sha.TransformFinalBlock(new byte[0], 0, 0);
                        if (size != meta.size || Hex(sha.Hash) != meta.sha256)
                            throw new InvalidDataException("程序文件校验失败。");
                        if (file != null) file.Flush(true);
                    }
                }
                if (names.Count != manifest.files.Count || done != manifest.size)
                    throw new InvalidDataException("安装包缺少文件。");
            }
        }
    }

    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern bool CreateDirectory(string path, IntPtr security);

    internal static string Install(Plan plan, string destination, IProgress<int> progress, CancellationToken cancel) {
        string target = Destination(destination), kind = Kind(plan.Edition);
        string parent = Path.GetDirectoryName(target);
        if (new DriveInfo(Path.GetPathRoot(target)).AvailableFreeSpace < Spec.payloads[kind].size + 65536)
            throw new IOException("可用磁盘空间不足。");
        string stage = Path.Combine(parent, ".tracefs-install-" + Guid.NewGuid().ToString("N"));
        var created = new List<string>();
        if (!CreateDirectory(stage, IntPtr.Zero))
            throw new IOException("无法创建临时安装目录，请检查父目录写入权限或路径长度。");
        bool committed = false;
        try {
            OrdinaryParent(stage);
            Verify(kind, stage, created, progress, cancel);
            string setting = Path.Combine(stage, Config);
            byte[] bytes = Encoding.UTF8.GetBytes(Json.Serialize(new {edition=plan.Edition, version=Spec.version}));
            using (var stream = new FileStream(setting, FileMode.CreateNew, FileAccess.Write)) {
                created.Add(setting);
                stream.Write(bytes, 0, bytes.Length);
                stream.Flush(true);
            }
            cancel.ThrowIfCancellationRequested();
            OrdinaryParent(stage);
            if (Directory.GetFileSystemEntries(stage).Length != created.Count)
                throw new IOException("临时安装目录已被更改。");
            // A target created by another process must never be replaced.
            Directory.Move(stage, target);
            committed = true;
            return target;
        } finally {
            if (!committed) {
                try {
                    OrdinaryParent(stage);
                    foreach (string path in created) File.Delete(path);
                    Directory.Delete(stage, false);
                } catch (IOException) {} catch (UnauthorizedAccessException) {}
            }
        }
    }

    static void WriteJson(object report) {
        byte[] bytes = Encoding.UTF8.GetBytes(Json.Serialize(report) + "\n");
        using (Stream stream = Console.OpenStandardOutput()) stream.Write(bytes, 0, bytes.Length);
    }
    [STAThread]
    static int Main(string[] args) {
        bool check = args.Length == 1 && args[0] == "--check";
        if (args.Length != 0 && !check) return 2;
        try {
            if (check) {
                foreach (var kind in Spec.payloads.Keys)
                    Verify(kind, null, null, null, CancellationToken.None);
                WriteJson(new {ok=true, edition=Spec.edition, version=Spec.version, editions=Choices,
                    @fixed=Choices.Length == 1,
                    recommended_desktop=Recommended("Lydian"), recommended_agent=Recommended("Lydix"),
                    hardware=Json.DeserializeObject(EditionHardware.Json()), payloads=Spec.payloads,
                    selections=Choices.Select(id => new {edition=id, payload=Kind(id),
                        effective=Effective(id), confirmation=id != Recommended(id)}).ToArray()});
                return 0;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new SetupWindow());
            return 0;
        } catch (Exception e) {
            if (check) WriteJson(new {ok=false, error=e.Message});
            else MessageBox.Show(e.Message, "TraceFS 安装失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}

internal sealed class SetupWindow : Form
{
    readonly ComboBox family = new ComboBox(), profile = new ComboBox();
    readonly TextBox location = new TextBox();
    readonly CheckBox shortcut = new CheckBox();
    readonly ProgressBar progress = new ProgressBar();
    readonly Button browse, start, cancel;
    readonly Label hardware, recommendation, details, notice, status;
    readonly bool fixedChoice = EditionInstaller.Spec.edition != "Auto";
    readonly Color blue = Color.FromArgb(17, 99, 203);
    readonly Color muted = Color.FromArgb(72, 88, 111);
    string previousDefault = "";
    bool finished;
    CancellationTokenSource running;

    T Place<T>(T control, int x, int y, int width, int height) where T : Control {
        control.SetBounds(x, y, width, height);
        Controls.Add(control);
        return control;
    }
    Label Caption(string text, int x, int y, int width, int height, Color color, float size = 9.5f, bool bold = false) {
        return Place(new Label {
            Text = text, AutoEllipsis = true, UseMnemonic = false, ForeColor = color,
            Font = new Font(Font.FontFamily, size, bold ? FontStyle.Bold : FontStyle.Regular)
        }, x, y, width, height);
    }
    Button ActionButton(string label, int x, int y, int width, bool primary = false) {
        var button = Place(new Button {
            Text = label, FlatStyle = FlatStyle.Flat, Cursor = Cursors.Hand,
            ForeColor = primary ? Color.White : ForeColor, BackColor = primary ? blue : Color.White
        }, x, y, width, 34);
        button.FlatAppearance.BorderColor = primary ? blue : Color.FromArgb(193, 203, 218);
        return button;
    }
    internal SetupWindow() {
        SuspendLayout();
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        AutoScroll = true;
        Font = new Font("Microsoft YaHei UI", 9.5f);
        BackColor = Color.White;
        ForeColor = Color.FromArgb(26, 44, 71);
        ClientSize = new Size(690, 530);
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        Text = "安装 TraceFS " + EditionInstaller.Spec.version;
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition = FormStartPosition.CenterScreen;
        Caption("安装 TraceFS", 28, 18, 305, 38, ForeColor, 18, true);
        Caption("离线安装  ·  " + EditionInstaller.Spec.version, 355, 28, 307, 25, muted)
            .TextAlign = ContentAlignment.TopRight;
        recommendation = Caption("正在识别本机配置…", 28, 66, 634, 25, blue, 11, true);
        hardware = Caption("", 28, 94, 634, 41, muted, 9);
        Caption("程序类型", 28, 138, 300, 22, ForeColor, 9.5f, true);
        Caption(fixedChoice ? "指定档位" : "性能档位", 355, 138, 307, 22, ForeColor, 9.5f, true);
        family.DropDownStyle = profile.DropDownStyle = ComboBoxStyle.DropDownList;
        Place(family, 30, 165, 300, 30);
        Place(profile, 357, 165, 303, 30);
        family.Items.AddRange(new[] {"桌面版（含智能体内核）", "智能体内核（仅 MCP 和命令行）"});
        family.SelectedIndexChanged += delegate { Populate(); };
        profile.SelectedIndexChanged += delegate { RefreshChoice(); };
        details = Caption("", 28, 204, 634, 42, muted);
        notice = Caption("", 28, 248, 634, 25, blue);
        Caption("安装位置", 28, 285, 200, 22, ForeColor, 9.5f, true);
        Caption("请选择父目录，程序将新建独立文件夹", 220, 285, 442, 22, muted, 9)
            .TextAlign = ContentAlignment.TopRight;
        Place(location, 30, 314, 537, 30);
        browse = ActionButton("浏览…", 575, 309, 85);
        browse.Click += ChooseFolder;
        Place(shortcut, 30, 352, 632, 27);
        Caption("安装后不会自动启动程序或注册系统服务。", 28, 386, 634, 24, muted, 9);
        Place(progress, 30, 418, 630, 6);
        status = Caption("", 28, 435, 634, 39, muted, 9);
        cancel = ActionButton("取消", 432, 476, 96);
        start = ActionButton("安装", 540, 476, 120, true);
        cancel.Click += delegate { Close(); };
        start.Click += BeginInstall;
        CancelButton = cancel;
        AcceptButton = start;
        FormClosing += delegate(object sender, FormClosingEventArgs args) {
            if (running == null) return;
            args.Cancel = true;
            running.Cancel();
            cancel.Enabled = false;
            status.Text = "正在取消并清理临时文件…";
        };
        EnableInputs(false);
        Shown += async delegate {
            try {
                string machine = await Task.Run(() => EditionHardware.Description());
                if (IsDisposed) return;
                hardware.Text = machine;
                family.SelectedIndex = EditionInstaller.Kind(EditionInstaller.Spec.edition) == "agent" ? 1 : 0;
                EnableInputs(true);
            } catch (Exception e) {
                if (!IsDisposed) recommendation.Text = "无法识别本机配置。" + e.Message;
            }
        };
        ResumeLayout(true);
    }
    void EnableInputs(bool enable) {
        family.Enabled = profile.Enabled = enable && !fixedChoice;
        location.ReadOnly = !enable;
        browse.Enabled = shortcut.Enabled = start.Enabled = enable;
    }
    string[] Family { get { return family.SelectedIndex == 1 ? EditionInstaller.Agent : EditionInstaller.Desktop; } }
    string Choice { get { return Family[profile.SelectedIndex]; } }
    string SuggestedName { get { return "TraceFS-" + Choice + "-" + EditionInstaller.Spec.version; } }
    void Populate() {
        profile.Items.Clear();
        string suggested = EditionInstaller.Recommended(Family[0]);
        for (int i = 0; i < Family.Length; ++i)
            profile.Items.Add(Family[i] + "  ·  " + EditionInstaller.Levels[i] + (Family[i] == suggested ? "（推荐）" : ""));
        profile.SelectedIndex = Array.IndexOf(Family, fixedChoice ? EditionInstaller.Spec.edition : suggested);
    }
    void RefreshChoice() {
        if (profile.SelectedIndex < 0) return;
        string choice = Choice, suggested = EditionInstaller.Recommended(choice);
        recommendation.Text = "本机推荐  " + suggested;
        details.Text = EditionInstaller.Description(choice);
        notice.ForeColor = suggested == choice ? blue : Color.FromArgb(162, 81, 6);
        notice.Text = suggested == choice
            ? "已选择推荐档位。程序会根据可用资源自动调整负载。"
            : "与推荐档位不同。安装时需要再次确认，运行上限为 " + EditionInstaller.Effective(choice) + "。";
        if (location.Text == previousDefault) {
            string parent = previousDefault == "" ? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData)
                                                  : Path.GetDirectoryName(previousDefault);
            previousDefault = location.Text = Path.Combine(parent, SuggestedName);
        }
        shortcut.Text = family.SelectedIndex == 1 ? "在桌面创建安装文件夹的快捷方式" : "在桌面创建 TraceFS 快捷方式";
        long bytes = EditionInstaller.Spec.payloads[EditionInstaller.Kind(choice)].size;
        status.Text = "程序文件约 " + Math.Ceiling((double)bytes / 1048576) + " MiB  ·  命令行帮助  TraceFS-Agent.exe cli --help";
    }
    void ChooseFolder(object sender, EventArgs args) {
        using (var picker = new FolderBrowserDialog {Description = "选择父目录，安装程序将在其中新建 " + SuggestedName}) {
            if (picker.ShowDialog(this) == DialogResult.OK)
                previousDefault = location.Text = Path.Combine(picker.SelectedPath, SuggestedName);
        }
    }
    static void AddShortcut(string target, string edition) {
        string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
        if (String.IsNullOrEmpty(desktop)) throw new DirectoryNotFoundException();
        string final = Path.Combine(desktop, "TraceFS " + edition + " " + EditionInstaller.Spec.version + ".lnk");
        string temp = Path.Combine(desktop, ".tracefs-" + Guid.NewGuid().ToString("N") + ".lnk");
        try {
            dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
            dynamic link = shell.CreateShortcut(temp);
            link.TargetPath = EditionInstaller.Kind(edition) == "agent" ? target : Path.Combine(target, "TraceFS.exe");
            link.WorkingDirectory = target;
            link.Save();
            File.Move(temp, final);
        } finally {
            if (File.Exists(temp)) File.Delete(temp);
        }
    }
    async void BeginInstall(object sender, EventArgs args) {
        if (finished) { Close(); return; }
        if (running != null) return;
        var plan = EditionInstaller.Select(Choice, warning => MessageBox.Show(this, warning, "确认非推荐档位",
            MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) == DialogResult.Yes);
        if (plan == null) return;
        string destination = location.Text;
        EnableInputs(false);
        running = new CancellationTokenSource();
        var token = running.Token;
        status.Text = "正在校验并安装程序文件…";
        progress.Value = 0;
        var update = new Progress<int>(step => { if (!finished && !IsDisposed) progress.Value = step; });
        try {
            string target = await Task.Run(() => EditionInstaller.Install(plan, destination, update, token));
            finished = true;
            progress.Value = 100;
            string suffix = "";
            if (shortcut.Checked) {
                try { AddShortcut(target, plan.Edition); }
                catch (Exception) { suffix = "  ·  未创建快捷方式，请检查桌面权限或重名文件。"; }
            }
            status.Text = "已安装 " + plan.Edition + suffix + "\n在安装目录的 PowerShell 中运行  .\\TraceFS-Agent.exe cli --help";
            cancel.Visible = false;
            start.Text = "完成";
            start.Enabled = true;
            start.Focus();
        } catch (OperationCanceledException) {
            status.Text = "安装已取消。";
        } catch (Exception e) {
            status.Text = "安装未完成，请检查安装位置和磁盘空间。";
            MessageBox.Show(this, e.Message, "安装未完成", MessageBoxButtons.OK, MessageBoxIcon.Error);
        } finally {
            running.Dispose();
            running = null;
            if (!finished) {
                progress.Value = 0;
                cancel.Enabled = true;
                EnableInputs(true);
            }
        }
    }
}
