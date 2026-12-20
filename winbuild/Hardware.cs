// Shared by the x64 installer and the optional standalone JSON probe.
// csc /platform:x64 /target:exe /define:TRACEFS_HARDWARE_EXE /out:TraceFS.Hardware.exe Hardware.cs
using System;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text;

internal static class EditionHardware
{
    private const ulong MiB = 1024UL * 1024UL;
    private const ulong GiB = 1024UL * MiB;
    private static readonly Lazy<Result> Cached = new Lazy<Result>(Probe);

    [StructLayout(LayoutKind.Sequential)]
    private struct MemoryStatus
    {
        internal uint Length, Load;
        internal ulong Total, Available, PageTotal, PageAvailable, VirtualTotal, VirtualAvailable, Extended;
    }

    // DXGI_ADAPTER_DESC1. SIZE_T must not be truncated to a DWORD (e.g. WMI AdapterRAM).
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
    private struct AdapterDesc
    {
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst=128)] internal string Name;
        internal uint Vendor, Device, Subsystem, Revision;
        internal UIntPtr DedicatedVideo, DedicatedSystem, SharedSystem;
        internal long Luid;
        internal uint Flags;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Architecture
    {
        internal uint Node;
        internal int Tiled, Uma, Coherent;
    }

    [DllImport("kernel32.dll")]
    private static extern bool GlobalMemoryStatusEx(ref MemoryStatus data);

    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("dxgi.dll", ExactSpelling=true)]
    private static extern int CreateDXGIFactory1(ref Guid iid, out IntPtr factory);

    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("dxcore.dll", ExactSpelling=true)]
    private static extern int DXCoreCreateAdapterFactory(ref Guid iid, out IntPtr factory);

    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("d3d12.dll", ExactSpelling=true)]
    private static extern int D3D12CreateDevice(IntPtr adapter, uint level, ref Guid iid, out IntPtr device);

    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("nvcuda.dll", ExactSpelling=true)]
    private static extern int cuInit(uint flags);

    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("nvcuda.dll", ExactSpelling=true)]
    private static extern int cuDeviceGetCount(out int count);

    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("nvcuda.dll", ExactSpelling=true)]
    private static extern int cuDeviceGet(out int device, int ordinal);

    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("nvcuda.dll", ExactSpelling=true)]
    private static extern int cuDeviceTotalMem_v2(out UIntPtr bytes, int device);

    private delegate int EnumAdapters1(IntPtr self, uint index, out IntPtr adapter);
    private delegate int GetDesc1(IntPtr self, out AdapterDesc desc);
    private delegate int GetByLuid(IntPtr self, ref long luid, ref Guid iid, out IntPtr adapter);
    private delegate int GetProperty(IntPtr self, uint property, UIntPtr size, out byte value);
    private delegate int CheckFeature(IntPtr self, uint feature, ref Architecture data, uint size);

    private static T Method<T>(IntPtr self, int slot) where T:class
    {
        IntPtr entry = Marshal.ReadIntPtr(Marshal.ReadIntPtr(self), slot * IntPtr.Size);
        return (T)(object)Marshal.GetDelegateForFunctionPointer(entry, typeof(T));
    }

    private static bool? Integrated(IntPtr adapter, long luid)
    {
        IntPtr factory = IntPtr.Zero, core = IntPtr.Zero, device = IntPtr.Zero;
        try
        {
            Guid factoryId = new Guid("78ee5945-c36e-4b13-a669-005dd11c0f06");
            Guid adapterId = new Guid("f0db4c7f-fe5a-42a2-bd62-f2a6cf6fc83e");
            byte value;
            if (DXCoreCreateAdapterFactory(ref factoryId, out factory) >= 0 &&
                Method<GetByLuid>(factory, 4)(factory, ref luid, ref adapterId, out core) >= 0 &&
                Method<GetProperty>(core, 6)(core, 12, (UIntPtr)1U, out value) >= 0)
                return value != 0; // DXCoreAdapterProperty::IsIntegrated
        }
        catch (DllNotFoundException) {}
        catch (EntryPointNotFoundException) {}
        finally
        {
            if (core != IntPtr.Zero) Marshal.Release(core);
            if (factory != IntPtr.Zero) Marshal.Release(factory);
        }
        // Windows versions without DXCore. Ask the driver, never infer from GPU branding.
        try
        {
            Guid id = new Guid("189819f1-1db6-4b57-be54-1821339b85f7");
            Architecture arch = new Architecture();
            if (D3D12CreateDevice(adapter, 0xb000, ref id, out device) >= 0 &&
                Method<CheckFeature>(device, 13)(device, 1, ref arch, (uint)Marshal.SizeOf(arch)) >= 0)
                return arch.Uma != 0;
        }
        catch (DllNotFoundException) {}
        catch (EntryPointNotFoundException) {}
        finally { if (device != IntPtr.Zero) Marshal.Release(device); }
        return null;
    }

    private sealed class Result
    {
        internal ulong Ram, Vram, Nvidia;
        internal int Cpu = Environment.ProcessorCount;
        internal string Name = "";
        internal bool Integrated, Unknown;
    }

    private static Result Probe()
    {
        Result result = new Result();
        MemoryStatus memory = new MemoryStatus();
        memory.Length = (uint)Marshal.SizeOf(memory);
        if (GlobalMemoryStatusEx(ref memory)) result.Ram = memory.Total;
        IntPtr factory = IntPtr.Zero;
        try
        {
            Guid id = new Guid("770aae78-f26f-4dba-a829-253c83d1b387");
            if (IntPtr.Size != 8 || CreateDXGIFactory1(ref id, out factory) < 0)
            {
                result.Unknown = true;
                return result;
            }
            EnumAdapters1 next = Method<EnumAdapters1>(factory, 12);
            for (uint i = 0; i < 64; i++)
            {
                IntPtr adapter;
                if (next(factory, i, out adapter) < 0) break;
                try
                {
                    AdapterDesc desc;
                    if (Method<GetDesc1>(adapter, 10)(adapter, out desc) < 0) continue;
                    if ((desc.Flags & 3) != 0) continue; // remote or software
                    bool? integrated = Integrated(adapter, desc.Luid);
                    if (!integrated.HasValue) { result.Unknown = true; continue; }
                    if (integrated.Value)
                    {
                        result.Integrated = true;
                        if (result.Name == "") result.Name = desc.Name;
                        continue;
                    }
                    ulong bytes = desc.DedicatedVideo.ToUInt64();
                    if (bytes > result.Vram)
                    {
                        result.Vram = bytes;
                        result.Name = desc.Name;
                    }
                    if (desc.Vendor == 0x10de) result.Nvidia = Math.Max(result.Nvidia, bytes);
                }
                finally { Marshal.Release(adapter); }
            }
        }
        catch (Exception) { result.Unknown = true; }
        finally { if (factory != IntPtr.Zero) Marshal.Release(factory); }
        return result;
    }

    internal static string Classify(ulong ramBytes, int cpu, ulong vramBytes)
    {
        if (ramBytes < 7680UL * MiB || cpu < 4) return "Locrian";
        if (vramBytes >= 8UL * GiB) return "Lydian";
        if (vramBytes >= 4UL * GiB) return "Ionian";
        return "Dorian";
    }

    internal static string Recommend()
    {
        Result r = Cached.Value;
        return Classify(r.Ram, r.Cpu, r.Vram);
    }

    internal static string Description()
    {
        Result r = Cached.Value;
        string gpu = r.Vram > 0 ? r.Name + " · " + (r.Vram / MiB) + " MiB 独立显存" :
                     r.Integrated ? r.Name + " · 核显" :
                     r.Unknown ? "无法确认独立显存" : "未检测到独显";
        return String.Format(CultureInfo.InvariantCulture, "{0:0.0} GiB 内存 · {1} 逻辑处理器 · {2}",
                             (double)r.Ram / GiB, r.Cpu, gpu);
    }

    // Check the CUDA driver's first visible device, which is what the worker uses.
    // Do not initialize CUDA when merely displaying the installer recommendation.
    private static ulong CudaMemory(Result r)
    {
        if (r.Nvidia == 0 || Recommend() == "Locrian") return 0;
        try
        {
            int count, device;
            UIntPtr bytes;
            if (cuInit(0) == 0 && cuDeviceGetCount(out count) == 0 && count > 0 &&
                cuDeviceGet(out device, 0) == 0 && cuDeviceTotalMem_v2(out bytes, device) == 0)
                return Math.Min(r.Nvidia, bytes.ToUInt64());
        }
        catch (Exception) {}
        return 0;
    }

    private static string Quote(string s)
    {
        StringBuilder output = new StringBuilder("\"");
        foreach (char c in s ?? "")
            if (c < 32 || c > 126 || c == '"' || c == '\\')
                output.Append("\\u").Append(((int)c).ToString("x4"));
            else output.Append(c);
        return output.Append('"').ToString();
    }

    internal static string Json()
    {
        Result r = Cached.Value;
        return "{\"ram_mib\":" + (r.Ram / MiB) + ",\"cpu_count\":" + r.Cpu +
               ",\"vram_mib\":" + (r.Vram / MiB) + ",\"cuda_mib\":" + (CudaMemory(r) / MiB) +
               ",\"integrated\":" + (r.Integrated ? "true" : "false") +
               ",\"unknown\":" + (r.Unknown ? "true" : "false") +
               ",\"name\":" + Quote(r.Name) + ",\"recommended\":" + Quote(Recommend()) + "}";
    }

#if TRACEFS_HARDWARE_EXE
    private static void Main() { Console.WriteLine(Json()); }
#endif
}
