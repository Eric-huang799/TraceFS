// Short-lived offline document reader. Only verified bytes arrive on stdin.
// No file paths, user expressions, hyperlinks, macros or PDF forms are opened.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.WindowsRuntime;
using System.Text;
using System.Web.Script.Serialization;
using Windows.Graphics.Imaging;
using Windows.Media.Ocr;

internal static class OcrWorker
{
    const int MaxBytes = 4 * 1024 * 1024;
    const int MaxChars = 500000;
    const int MaxPixels = 16000000;
    const int MaxPages = 64;
    const int MaxOcrPages = 8;
    static int chars;
    static List<object> parts = new List<object>();
    static OcrEngine engine;
    sealed class Limit : Exception {}
    sealed class EngineMissing : Exception {}

    [StructLayout(LayoutKind.Sequential)]
    struct JobLimits
    {
        public long processTime, jobTime;
        public uint flags;
        public UIntPtr minWorkingSet, maxWorkingSet;
        public uint active;
        public UIntPtr affinity;
        public uint priority, scheduling;
        public ulong reads, writes, other, readBytes, writtenBytes, otherBytes;
        public UIntPtr processMemory, jobMemory, peakProcess, peakJob;
    }
    [DllImport("kernel32.dll")] static extern IntPtr CreateJobObject(IntPtr attrs, string name);
    [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(
        IntPtr job, int kind, ref JobLimits limits, int bytes);
    [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr proc);
    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();

    static void Restrict()
    {
        // Keep the anonymous job until this one-shot process exits. Bound native
        // parser allocations too, and do not allow the worker to spawn children.
        var job = CreateJobObject(IntPtr.Zero, null);
        var limits = new JobLimits { flags = 0x100 | 0x8, active = 1,
                                    processMemory = new UIntPtr(512u * 1024 * 1024) };
        if (job == IntPtr.Zero ||
            !SetInformationJobObject(job, 9, ref limits, Marshal.SizeOf(typeof(JobLimits))) ||
            !AssignProcessToJobObject(job, GetCurrentProcess())) throw new Limit();
    }

    static OcrEngine Engine()
    {
        if (engine == null)
        {
            // The simplified Chinese recognizer also supports Latin text.
            var languages = OcrEngine.AvailableRecognizerLanguages;
            var selected = languages.FirstOrDefault(l => l.LanguageTag.StartsWith("zh-Hans"))
                ?? languages.FirstOrDefault(l => l.LanguageTag.StartsWith("zh"))
                ?? languages.FirstOrDefault(l => l.LanguageTag.StartsWith("en"))
                ?? languages.FirstOrDefault();
            if (selected != null) engine = OcrEngine.TryCreateFromLanguage(selected);
            if (engine == null) throw new EngineMissing();
        }
        return engine;
    }

    static void Add(int page, bool ocr, string text)
    {
        chars = checked(chars + text.Length);
        if (chars > MaxChars) throw new Limit();
        parts.Add(new { page, ocr, text });
    }

    static string Recognize(SoftwareBitmap bitmap)
    {
        var result = Engine().RecognizeAsync(bitmap).GetAwaiter().GetResult();
        return String.Join("\n", result.Lines.Select(line => line.Text));
    }

    static void Image(byte[] data)
    {
        Engine();
        using (var stream = new MemoryStream(data, false).AsRandomAccessStream())
        {
            var decoder = BitmapDecoder.CreateAsync(stream).GetAwaiter().GetResult();
            uint w = decoder.PixelWidth, h = decoder.PixelHeight;
            if (w == 0 || h == 0 || w > 8192 || h > 8192 || (long)w*h > MaxPixels)
                throw new Limit();
            double scale = Math.Min(1, Math.Min(3000, OcrEngine.MaxImageDimension) / (double)Math.Max(w,h));
            var resize = new BitmapTransform {
                ScaledWidth = (uint)Math.Max(1, Math.Round(w * scale)),
                ScaledHeight = (uint)Math.Max(1, Math.Round(h * scale))
            };
            using (var image = decoder.GetSoftwareBitmapAsync(BitmapPixelFormat.Bgra8,
                BitmapAlphaMode.Premultiplied, resize, ExifOrientationMode.RespectExifOrientation,
                ColorManagementMode.DoNotColorManage).GetAwaiter().GetResult())
            {
                Add(0, true, Recognize(image));
            }
        }
    }

    // Only the bundled native PDFium is used. We never register JavaScript,
    // form handlers, attachment callbacks or a custom URI loader.
    const string PdfDll = "pdfium.dll";
    [DllImport("kernel32.dll")] static extern bool SetDefaultDllDirectories(uint directories);
    [DllImport(PdfDll)] static extern void FPDF_InitLibrary();
    [DllImport(PdfDll)] static extern void FPDF_DestroyLibrary();
    [DllImport(PdfDll)] static extern IntPtr FPDF_LoadMemDocument(IntPtr data, int size, IntPtr password);
    [DllImport(PdfDll)] static extern void FPDF_CloseDocument(IntPtr doc);
    [DllImport(PdfDll)] static extern int FPDF_GetPageCount(IntPtr doc);
    [DllImport(PdfDll)] static extern IntPtr FPDF_LoadPage(IntPtr doc, int page);
    [DllImport(PdfDll)] static extern void FPDF_ClosePage(IntPtr page);
    [DllImport(PdfDll)] static extern IntPtr FPDFText_LoadPage(IntPtr page);
    [DllImport(PdfDll)] static extern void FPDFText_ClosePage(IntPtr text);
    [DllImport(PdfDll)] static extern int FPDFText_CountChars(IntPtr text);
    [DllImport(PdfDll)] static extern int FPDFText_GetText(IntPtr text, int start, int count, IntPtr buffer);
    [DllImport(PdfDll)] static extern float FPDF_GetPageWidthF(IntPtr page);
    [DllImport(PdfDll)] static extern float FPDF_GetPageHeightF(IntPtr page);
    [DllImport(PdfDll)] static extern IntPtr FPDFBitmap_Create(int w, int h, int alpha);
    [DllImport(PdfDll)] static extern void FPDFBitmap_Destroy(IntPtr buffer);
    [DllImport(PdfDll)] static extern IntPtr FPDFBitmap_GetBuffer(IntPtr buffer);
    [DllImport(PdfDll)] static extern void FPDFBitmap_FillRect(IntPtr buffer, int x, int y,
        int w, int h, uint color);
    [DllImport(PdfDll)] static extern void FPDF_RenderPageBitmap(IntPtr buffer, IntPtr page,
        int x, int y, int width, int height, int rotate, int flags);

    static string PageText(IntPtr page)
    {
        var text = FPDFText_LoadPage(page);
        if (text == IntPtr.Zero) throw new InvalidDataException();
        try
        {
            int count = FPDFText_CountChars(text);
            if (count < 0) throw new InvalidDataException();
            if (count == 0) return "";
            if (count > MaxChars - chars) throw new Limit();
            var output = Marshal.AllocHGlobal(4 * count + 2);
            try
            {
                int length = FPDFText_GetText(text, 0, count, output);
                if (length < 1 || length > 2 * count + 1) throw new InvalidDataException();
                return Marshal.PtrToStringUni(output, length - 1);
            }
            finally { Marshal.FreeHGlobal(output); }
        }
        finally { FPDFText_ClosePage(text); }
    }

    static string ReadScan(IntPtr page)
    {
        Engine();
        double w = FPDF_GetPageWidthF(page), h = FPDF_GetPageHeightF(page);
        if (!(w >= 1 && h >= 1 && w <= 20000 && h <= 20000)) throw new Limit();
        double scale = Math.Min(3, Math.Min(2400, OcrEngine.MaxImageDimension) / Math.Max(w,h));
        int width = Math.Max(1, (int)Math.Round(w * scale));
        int height = Math.Max(1, (int)Math.Round(h * scale));
        var surface = FPDFBitmap_Create(width, height, 1);
        if (surface == IntPtr.Zero) throw new Limit();
        try
        {
            FPDFBitmap_FillRect(surface, 0, 0, width, height, 0xffffffff);
            FPDF_RenderPageBitmap(surface, page, 0, 0, width, height, 0, 0);
            byte[] data = new byte[width * height * 4];
            Marshal.Copy(FPDFBitmap_GetBuffer(surface), data, 0, data.Length);
            using (var image = SoftwareBitmap.CreateCopyFromBuffer(data.AsBuffer(),
                BitmapPixelFormat.Bgra8, width, height, BitmapAlphaMode.Premultiplied))
            {
                return Recognize(image);
            }
        }
        finally { FPDFBitmap_Destroy(surface); }
    }

    static void Pdf(byte[] data, bool ocr)
    {
        if (!SetDefaultDllDirectories(0x200 | 0x800)) throw new InvalidDataException();
        FPDF_InitLibrary();
        GCHandle pinned = GCHandle.Alloc(data, GCHandleType.Pinned);
        IntPtr doc = IntPtr.Zero;
        try
        {
            doc = FPDF_LoadMemDocument(pinned.AddrOfPinnedObject(), data.Length, IntPtr.Zero);
            if (doc == IntPtr.Zero) throw new InvalidDataException();
            int count = FPDF_GetPageCount(doc), scans = 0;
            if (count < 1) throw new InvalidDataException();
            if (count > MaxPages) throw new Limit();
            for (int i = 0; i < count; ++i)
            {
                IntPtr page = FPDF_LoadPage(doc, i);
                if (page == IntPtr.Zero) throw new InvalidDataException();
                try
                {
                    string text = PageText(page);
                    bool scan = ocr && String.IsNullOrWhiteSpace(text);
                    if (scan && ++scans > MaxOcrPages) throw new Limit();
                    Add(i+1, scan, scan ? ReadScan(page) : text);
                }
                finally { FPDF_ClosePage(page); }
            }
        }
        finally
        {
            if (doc != IntPtr.Zero) FPDF_CloseDocument(doc);
            pinned.Free();
            FPDF_DestroyLibrary();
        }
    }

    [MTAThread]
    static int Main(string[] args)
    {
        try
        {
            if (args.Length != 1) return 1;
            Restrict();
            byte[] data;
            using (var input = Console.OpenStandardInput())
            using (var mem = new MemoryStream())
            {
                var block = new byte[65536];
                int read;
                while ((read = input.Read(block, 0, block.Length)) > 0)
                {
                    if (mem.Length + read > MaxBytes) throw new Limit();
                    mem.Write(block, 0, read);
                }
                data = mem.ToArray();
            }
            if (args[0] == "image") Image(data);
            else if (args[0] == "pdf" || args[0] == "pdf-ocr") Pdf(data, args[0] == "pdf-ocr");
            else return 1;
            var json = new JavaScriptSerializer { MaxJsonLength = 3200000 };
            byte[] output = Encoding.UTF8.GetBytes(json.Serialize(parts));
            using (var stdout = Console.OpenStandardOutput()) stdout.Write(output, 0, output.Length);
            return 0;
        }
        catch (EngineMissing) { return 2; }
        catch (Limit) { return 3; }
        catch (OutOfMemoryException) { return 3; }
        catch (DllNotFoundException) { return 4; }
        catch (Exception) { return 1; }
    }
}
