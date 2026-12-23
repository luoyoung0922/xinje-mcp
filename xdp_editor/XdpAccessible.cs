using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using Accessibility;

public static class XdpAccessible {
    [DllImport("oleacc.dll")]
    static extern int AccessibleObjectFromWindow(IntPtr hwnd, uint objectId, ref Guid iid,
        [MarshalAs(UnmanagedType.Interface)] out IAccessible accessible);
    [DllImport("oleacc.dll")]
    static extern int AccessibleChildren(IAccessible container, int start, int count,
        [Out, MarshalAs(UnmanagedType.LPArray, SizeParamIndex=2)] object[] children, out int obtained);

    public class Node {
        public string id, parent, name, control, default_action, value, description;
        public int depth, role, state;
        public string source = "msaa";
    }
    static IAccessible Root(long hwnd) {
        Guid iid = new Guid("618736e0-3c3d-11cf-810c-00aa00389b71");
        IAccessible root;
        int result = AccessibleObjectFromWindow(new IntPtr(hwnd), 0xfffffffc, ref iid, out root);
        if (result != 0 || root == null) throw new InvalidOperationException("MSAA unavailable: " + result);
        return root;
    }
    static object[] Children(IAccessible item) {
        int count = item.accChildCount, obtained;
        if (count>6000) throw new InvalidOperationException("Too many controls");
        var children = new object[count];
        AccessibleChildren(item, 0, count, children, out obtained);
        if (obtained != count) Array.Resize(ref children, obtained);
        return children;
    }
    static void Visit(IAccessible item, object child, long hwnd, string path, string parent,
        int depth, int maxDepth, int limit, List<Node> nodes) {
        if (nodes.Count >= limit || depth > maxDepth) return;
        try {
            int role = Convert.ToInt32(item.get_accRole(child));
            var node = new Node { id="msaa:" + hwnd + ":" + path, parent=parent,
                name=item.get_accName(child) ?? "", role=role, state=Convert.ToInt32(item.get_accState(child)),
                control=role == 36 ? "ControlType.TreeItem" : "MSAA.Role." + role,
                depth=depth, default_action=item.get_accDefaultAction(child) ?? "" };
            if(role==29 || role==42 || role==34) {
                try {node.value=item.get_accValue(child);} catch(COMException) {}
                try {node.description=item.get_accDescription(child);} catch(COMException) {}
            }
            nodes.Add(node);
            if (Convert.ToInt32(child) != 0) return;
            object[] children = Children(item);
            for (int index=0; index<children.Length && nodes.Count<limit; index++) {
                IAccessible nested = children[index] as IAccessible;
                string subpath = path.Length == 0 ? index.ToString() : path + "." + index;
                if (nested != null) Visit(nested, 0, hwnd, subpath, node.id, depth+1, maxDepth, limit, nodes);
                else if (children[index] is int) Visit(item, children[index], hwnd, subpath, node.id, depth+1, maxDepth, limit, nodes);
            }
        } catch (COMException) { }
    }
    public static Node[] Snapshot(long hwnd, int limit, int depth) {
        var nodes = new List<Node>();
        Visit(Root(hwnd), 0, hwnd, "", null, 0, depth, limit, nodes);
        return nodes.ToArray();
    }
    public static void InvokeMenu(long hwnd, string path, string expected) {
#if OPERATOR
        string[] allowed={"上传用户程序","下载用户程序"};
#else
        string[] allowed={"命令语/梯形图显示","语法检查","工程另存为","打开工程"};
#endif
        if (Array.IndexOf(allowed, expected)<0)
            throw new InvalidOperationException("Menu is not allowed for background execution");
        IAccessible item=Root(hwnd); object child=0;
        foreach(string step in path.Split('.')) {
            object[] children=Children(item); int index=int.Parse(step);
            if(index<0 || index>=children.Length) throw new InvalidOperationException("Stale menu path");
            IAccessible nested=children[index] as IAccessible;
            if(nested!=null) {item=nested; child=0;} else child=children[index];
        }
        if(item.get_accName(child)!=expected || Convert.ToInt32(item.get_accRole(child))!=12)
            throw new InvalidOperationException("Menu changed; inspect again");
        if((Convert.ToInt32(item.get_accState(child))&1)!=0) throw new InvalidOperationException("Menu disabled");
        item.accDoDefaultAction(child);
    }

    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h,uint flag);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern int GetWindowText(IntPtr h,System.Text.StringBuilder title,int count);
    static void Main(string[] args) {
        Console.OutputEncoding=new System.Text.UTF8Encoding(false);
        try {
            uint pid;
            long h=long.Parse(args[0]);
            GetWindowThreadProcessId(new IntPtr(h),out pid);
            if(pid==0 || pid!=uint.Parse(args[1]) ||
                !System.Diagnostics.Process.GetProcessById((int)pid).ProcessName.Equals("XDPPro",StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Editor changed");
#if OPERATOR
            if (args.Length!=4 || (args[2]!="上传用户程序" && args[2]!="下载用户程序") || !Environment.UserInteractive)
                throw new InvalidOperationException("Interactive operator required");
            var owner=System.Diagnostics.Process.GetProcessById((int)pid);
            var label=args[2]=="下载用户程序" ? "软件 → PLC，可能导致停机或覆盖程序" : "PLC → 软件，将读入当前工程";
            var started=DateTime.UtcNow;
            if(System.Windows.Forms.MessageBox.Show("仅限获授权的现场操作员。请最后核对实体目标、设备状态和已保存的备份。命令可能立即执行。\n"+label+"\n"+args[3]+"\n确认现在发起？","信捷 · "+args[2],System.Windows.Forms.MessageBoxButtons.YesNo,System.Windows.Forms.MessageBoxIcon.Warning,System.Windows.Forms.MessageBoxDefaultButton.Button2)!=System.Windows.Forms.DialogResult.Yes || (DateTime.UtcNow-started).TotalSeconds>45)
                throw new InvalidOperationException("Cancelled or expired");
            if(!args[3].StartsWith("信捷PLC编程工具软件 - ") || !Environment.UserInteractive)
                throw new InvalidOperationException("Invalid project title");
            uint current;
            GetWindowThreadProcessId(new IntPtr(h),out current);
            if(current!=pid || owner.HasExited)throw new InvalidOperationException("Editor changed");
            var title=new System.Text.StringBuilder(2048);
            GetWindowText(GetAncestor(new IntPtr(h),2),title,title.Capacity);
            if(title.ToString()!=args[3])throw new InvalidOperationException("Project changed");
#else
            if(args.Length!=2 && args.Length!=3) throw new InvalidOperationException("Invalid command");
#endif
            var nodes=Snapshot(h,6000,16);
            if(args.Length>=3) {
                var options=Array.FindAll(nodes,n=>n.name==args[2] && n.role==12);
                if(options.Length!=1) throw new InvalidOperationException("Missing or ambiguous menu item");
                InvokeMenu(h,options[0].id.Split(':')[2],args[2]);
            } else {
                Console.WriteLine(new System.Web.Script.Serialization.JavaScriptSerializer().Serialize(nodes));
            }
        } catch(Exception e) {
            Console.Error.WriteLine(e.Message); Environment.ExitCode=1;
        }
    }
}
