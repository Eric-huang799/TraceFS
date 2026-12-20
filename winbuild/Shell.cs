using System;
using System.IO;
using System.Text;
using System.Drawing;
using System.Threading.Tasks;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

// Windows' native folder picker, with address bar and new-folder support.
static class Picker {
    [ComImport, Guid("d57c7288-d4ad-4768-be02-9d969532d960"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IDialog {
        [PreserveSig] int Show(IntPtr owner);
        void Types(); void TypeIndex(); void GetIndex(); void Advise(); void Unadvise();
        void Options(uint options); void GetOptions(out uint options);
        void Default(); void Folder(); void GetFolder(); void Current(); void Name(); void GetName();
        void Title([MarshalAs(UnmanagedType.LPWStr)] string title);
        void Label(); void NameLabel(); void GetResult(out IItem result);
    }
    [ComImport, Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IItem {
        void Bind(); void Parent();
        void Display(uint kind, [MarshalAs(UnmanagedType.LPWStr)] out string path);
    }
    internal static string Directory(IntPtr hwnd, string title) {
        var picker=(IDialog)Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")));
        try {
            uint flags;
            picker.GetOptions(out flags);
            picker.Options(flags|0x20u|0x40u);
            picker.Title(title);
            int result=picker.Show(hwnd);
            if (result==unchecked((int)0x800704C7)) return "";
            Marshal.ThrowExceptionForHR(result);
            IItem item;
            picker.GetResult(out item);
            try { string path; item.Display(0x80058000u,out path); return path; }
            finally { Marshal.ReleaseComObject(item); }
        } finally { Marshal.ReleaseComObject(picker); }
    }
}

class TraceWindow : Form {
    const string Origin="https://app.tracefs.invalid/";
    readonly WebView2 view=new WebView2();
    readonly JavaScriptSerializer json=new JavaScriptSerializer { MaxJsonLength=14000000 };
    readonly StreamReader input=new StreamReader(Console.OpenStandardInput(),new UTF8Encoding(false));
    readonly StreamWriter output=new StreamWriter(Console.OpenStandardOutput(),new UTF8Encoding(false)) { AutoFlush=true };
    readonly string profile;
    readonly bool check;
    readonly bool checkAI;
    bool writing, closing;
    int grip;
    [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("dwmapi.dll")] static extern int DwmExtendFrameIntoClientArea(IntPtr hwnd,ref Insets size);
    struct Insets { public int left,right,top,bottom; }

    [STAThread] static int Main(string[] args) {
        SetProcessDpiAwarenessContext(new IntPtr(-4));
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var window=new TraceWindow(args[0], args.Length>1, Array.IndexOf(args,"--ai")>=0)) Application.Run(window);
        return Environment.ExitCode;
    }
    TraceWindow(string path,bool test,bool ai) {
        profile=path;
        check=test;
        checkAI=test && ai;
        if (check) Environment.ExitCode=1;
        Text="TraceFS";
        Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor=Color.White;
        FormBorderStyle=FormBorderStyle.None;
        StartPosition=FormStartPosition.CenterScreen;
        var area=Screen.PrimaryScreen.WorkingArea;
        float scale;
        using (var g=Graphics.FromHwnd(IntPtr.Zero)) scale=g.DpiX/96f;
        grip=Math.Max(4,(int)(4*scale));
        MinimumSize=new Size(Math.Min(area.Width,(int)(820*scale)), Math.Min(area.Height,(int)(560*scale)));
        Size=new Size(Math.Min((int)(1290*scale),area.Width-24),Math.Min((int)(854*scale),area.Height-30));
        Padding=new Padding(grip);
        MaximizedBounds=area;
        view.Dock=DockStyle.Fill;
        view.DefaultBackgroundColor=Color.White;
        Controls.Add(view);
        Shown+=async delegate {
            try { await Init(); }
            catch(Exception ex) { if (!closing && !IsDisposed) Fatal(ex); }
        };
        FormClosing+=delegate(object sender,FormClosingEventArgs e) {
            if (writing && e.CloseReason==CloseReason.UserClosing) {
                e.Cancel=true;
                view.CoreWebView2.PostWebMessageAsJson("{\"event\":\"busy\"}");
            } else closing=true;
        };
    }
    protected override CreateParams CreateParams {
        get { var cp=base.CreateParams; cp.Style |= 0x00040000|0x00080000|0x00020000|0x00010000; return cp; }
    }
    protected override void OnHandleCreated(EventArgs e) {
        base.OnHandleCreated(e);
        var insets=new Insets {left=1,right=1,top=1,bottom=1};
        DwmExtendFrameIntoClientArea(Handle,ref insets);
    }
    protected override void WndProc(ref Message msg) {
        if (msg.Msg==0x83 && msg.WParam!=IntPtr.Zero) { msg.Result=IntPtr.Zero; return; }
        if (msg.Msg==0x84 && WindowState==FormWindowState.Normal) {
            Point p=PointToClient(new Point((short)msg.LParam.ToInt64(),(short)(msg.LParam.ToInt64()>>16)));
            bool l=p.X<grip, r=p.X>=ClientSize.Width-grip, t=p.Y<grip, b=p.Y>=ClientSize.Height-grip;
            int hit=t?(l?13:r?14:12):b?(l?16:r?17:15):l?10:r?11:0;
            if (hit!=0) {msg.Result=(IntPtr)hit; return;}
        }
        base.WndProc(ref msg);
    }
    void Fatal(Exception ex) {
        Environment.ExitCode=1;
        if (!check) MessageBox.Show(this,"请检查 Microsoft Edge WebView2 运行时。\n"+ex.Message,"TraceFS");
        else File.WriteAllText(Path.Combine(profile,"failure.txt"),ex.ToString());
        writing=false;
        Close();
    }
    async Task Init() {
        var env=await CoreWebView2Environment.CreateAsync(null,Path.Combine(profile,"WebView"));
        if (closing || IsDisposed) return;
        await view.EnsureCoreWebView2Async(env);
        if (closing || IsDisposed) return;
        var w=view.CoreWebView2;
        w.Settings.AreDevToolsEnabled=false;
        w.Settings.AreDefaultContextMenusEnabled=false;
        w.Settings.AreHostObjectsAllowed=false;
        w.Settings.IsStatusBarEnabled=false;
        w.Settings.IsZoomControlEnabled=false;
        w.Settings.IsNonClientRegionSupportEnabled=true;
        w.Settings.AreBrowserAcceleratorKeysEnabled=false;
        w.SetVirtualHostNameToFolderMapping("app.tracefs.invalid",Path.Combine(Application.StartupPath,"web"),CoreWebView2HostResourceAccessKind.Deny);
        string url=Origin+"index.html"+(checkAI?"?check=1&ai=1":check?"?check=1":"");
        w.NavigationStarting+=(s,e)=>{e.Cancel=e.Uri!=url;};
        w.NewWindowRequested+=(s,e)=>{e.Handled=true;};
        w.PermissionRequested+=(s,e)=>{e.State=CoreWebView2PermissionState.Deny;};
        w.DownloadStarting+=(s,e)=>{e.Cancel=true;};
        w.WebMessageReceived+=Message;
        w.Navigate(url);
        ReadReplies();
    }
    async void ReadReplies() {
        try {
            while (!IsDisposed) {
                string line=await input.ReadLineAsync();
                if (closing || IsDisposed || Disposing) return;
                if (line==null) { Close(); return; }
                if (writing && line.Contains("\"id\":"+writeId+",")) writing=false;
                view.CoreWebView2.PostWebMessageAsJson(line);
            }
        } catch(Exception ex) { if (!closing && !IsDisposed) Fatal(ex); }
    }
    int writeId;
    async void Message(object sender,CoreWebView2WebMessageReceivedEventArgs ev) {
        if (!ev.Source.StartsWith(Origin,StringComparison.Ordinal)) return;
        var w=view.CoreWebView2;
        int id=0;
        try {
            var request=json.Deserialize<Dictionary<string,object>>(ev.WebMessageAsJson);
            id=Convert.ToInt32(request["id"]);
            string op=(string)request["op"];
            var args=(Dictionary<string,object>)request["args"];
            string value="";
            switch(op) {
                case "minimize": WindowState=FormWindowState.Minimized; break;
                case "maximize":
                    if (WindowState==FormWindowState.Normal) {
                        var screen=Screen.FromControl(this);
                        MaximizedBounds=new Rectangle(Point.Empty,screen.WorkingArea.Size);
                        WindowState=FormWindowState.Maximized;
                    } else WindowState=FormWindowState.Normal;
                    break;
                case "close": Close(); return;
                case "pickDir":
                    value=Picker.Directory(Handle,(string)args["title"]); break;
                case "pickFile":
                    using (var dlg=new OpenFileDialog {Title=args.ContainsKey("title") ? (string)args["title"] : "选择需要反查的文件", RestoreDirectory=true})
                        if(dlg.ShowDialog(this)==DialogResult.OK) value=dlg.FileName;
                    break;
                case "dropFile":
                    var obj=ev.AdditionalObjects[0] as CoreWebView2File;
                    if(obj!=null && File.Exists(obj.Path)) value=obj.Path;
                    break;
                case "copy":
                    Clipboard.SetText((string)args["text"]); break;
                case "capture":
                    if (!check) return;
                    using(var image=File.Create(Path.Combine(profile,"window"+id+".png")))
                        await w.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,image);
                    break;
                case "finished":
                    if (!check) return;
                    File.WriteAllText(Path.Combine(profile,"result.json"),json.Serialize(args));
                    Environment.ExitCode=(bool)args["ok"]?0:1;
                    Close(); return;
                default:
                    if(op=="create" || op=="apply") { writing=true; writeId=id; }
                    output.WriteLine(json.Serialize(request));
                    return;
            }
            if (!IsDisposed) w.PostWebMessageAsJson(json.Serialize(new {id=id,data=value}));
        } catch(Exception ex) {
            if (!IsDisposed) w.PostWebMessageAsJson(json.Serialize(new {id=id,error=ex.Message}));
        }
    }
}
