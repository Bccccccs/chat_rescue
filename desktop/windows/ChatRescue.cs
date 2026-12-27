// Native WPF shell. Database operations stay in the Python backend.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Markup;
using Microsoft.Win32;

namespace ChatRescueWindows {
public class Wizard : Window {
    readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 16000000 };
    readonly string[] titles = { "选择两个账号", "核对聊天记录", "确认恢复" };
    readonly string[] subtitles = { "误删的一方接收记录，保留聊天的一方提供记录。先读谁都可以。", "先看将替换的内容，这一步不会修改电脑微信。", "请保留备份，恢复后在电脑微信中查看这段聊天。" };
    readonly Brush blue = ColorBrush("#2463EB"), ink = ColorBrush("#17263D"), muted = ColorBrush("#6E7D92"), teal = ColorBrush("#158A78");
    Dictionary<string, object> config, environment, plan, simulation, previousSettings;
    readonly Dictionary<string, object>[] accounts = { Account(), Account() };
    readonly List<Dictionary<string, object>> candidates = new List<Dictionary<string, object>>();
    CheckBox authorization;
    StackPanel nav, page; Grid shell; TextBlock title, subtitle, stepLabel, status, topStatus;
    ProgressBar progress; Button[] steps = new Button[3];
    string checkedVersion = "";
    string executable = "", work = "", taskId = "", historyPlan = "", message = "先检查本机微信，再读取来源与目标账号。";
    int step; int readingIndex=-1; bool busy, prepared, identityConfirmed, previewConfirmed, clientConfirmed, loadedSettings;
    readonly bool[] accountVerified = { false, false };
    readonly string[] accountReadErrors = { "", "" };
    readonly SourceImportFlow sourceImport = new SourceImportFlow();
    bool includeVoice, includeAttachments;

    static Brush ColorBrush(string hex) { return new SolidColorBrush((Color)ColorConverter.ConvertFromString(hex)); }
    static Dictionary<string, object> Account() { return D("owner", "", "root", "", "keys", "", "nickname", ""); }
    static Dictionary<string, object> D(params object[] pairs) { var result = new Dictionary<string, object>(); for (int i=0; i<pairs.Length; i+=2) result[(string)pairs[i]]=pairs[i+1]; return result; }
    static Dictionary<string, object> Obj(object value) { return value as Dictionary<string, object> ?? new Dictionary<string, object>(); }
    static object Get(Dictionary<string, object> d, string key) { object v; return d != null && d.TryGetValue(key,out v) ? v : null; }
    static string S(Dictionary<string, object> d, string key) { return Convert.ToString(Get(d,key)) ?? ""; }
    static bool B(Dictionary<string, object> d, string key) { return Get(d,key) is bool && (bool)Get(d,key); }
    static int N(Dictionary<string, object> d, string key) { object v=Get(d,key); return v==null ? 0 : Convert.ToInt32(v); }
    static object[] A(object v) { return v as object[] ?? new object[0]; }
    string AccountName(int i) {var c=SelectedDirectory(i);string role=i==0?"目标账号":"来源账号";if(!accountVerified[i]&&A(Get(c,"nickname_hints")).Length>1)return role;string name=!accountVerified[i]?S(c,"nickname"):"";if(name.Length==0)name=S(accounts[i],"nickname");return name.Length>0?name:role;}

    public Wizard() {
        Title="Chat Rescue · Windows 实验版"; Width=1180; Height=850; MinWidth=1030; MinHeight=740;
        WindowStartupLocation=WindowStartupLocation.CenterScreen;
        FontFamily=new FontFamily("Microsoft YaHei UI"); FontSize=14; Foreground=ink; Background=ColorBrush("#F7F9FC");
        config=Obj(json.DeserializeObject(File.ReadAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"backend-config.json"),Encoding.UTF8)));
        foreach(string key in new[]{"python","sqlcipher","repository","workspace","client_manifest"})
            if(S(config,key).Length>0)config[key]=BackendTransport.ResolveConfiguredPath(AppDomain.CurrentDomain.BaseDirectory,S(config,key));
        executable=S(config,"executable");
        if(S(config,"client_manifest").Length>0)executable=BackendTransport.ResolveConfiguredPath(AppDomain.CurrentDomain.BaseDirectory,executable);
        Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Parse(@"<ResourceDictionary xmlns='http://schemas.microsoft.com/winfx/2006/xaml/presentation' xmlns:x='http://schemas.microsoft.com/winfx/2006/xaml'>
          <Style TargetType='Button'><Setter Property='Padding' Value='18,11'/><Setter Property='Cursor' Value='Hand'/><Setter Property='Background' Value='#EDF2F8'/><Setter Property='Foreground' Value='#263C58'/><Setter Property='BorderThickness' Value='0'/><Setter Property='Margin' Value='0,0,10,0'/><Setter Property='Template'><Setter.Value><ControlTemplate TargetType='Button'><Border x:Name='B' Background='{TemplateBinding Background}' Padding='{TemplateBinding Padding}' CornerRadius='9'><ContentPresenter HorizontalAlignment='Center' VerticalAlignment='Center'/></Border><ControlTemplate.Triggers><Trigger Property='IsMouseOver' Value='True'><Setter TargetName='B' Property='Opacity' Value='.82'/></Trigger><Trigger Property='IsEnabled' Value='False'><Setter TargetName='B' Property='Opacity' Value='.42'/></Trigger></ControlTemplate.Triggers></ControlTemplate></Setter.Value></Setter></Style>
          <Style TargetType='TextBox'><Setter Property='Padding' Value='11,9'/><Setter Property='BorderBrush' Value='#DCE4EE'/><Setter Property='BorderThickness' Value='1'/><Setter Property='VerticalContentAlignment' Value='Center'/></Style>
          <Style TargetType='ComboBox'><Setter Property='Padding' Value='9'/><Setter Property='MinHeight' Value='38'/><Setter Property='HorizontalContentAlignment' Value='Stretch'/></Style>
        </ResourceDictionary>"));
        BuildShell(); Render();
        Loaded += delegate { Run("正在检查本机环境…",D("action","status"),AcceptStatus); };
        Closing += delegate(object sender,System.ComponentModel.CancelEventArgs e) { if(busy) { e.Cancel=true; MessageBox.Show(this,"当前本机操作尚未结束，请等待回执后关闭窗口。","操作进行中"); } };
    }

    void BuildShell() {
        shell=new Grid(); shell.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(235)}); shell.ColumnDefinitions.Add(new ColumnDefinition()); Content=shell;
        var side=new DockPanel{Background=Brushes.White,Margin=new Thickness(0,0,1,0)}; shell.Children.Add(side);
        var brand=new StackPanel{Margin=new Thickness(23,30,15,30)};
        brand.Children.Add(Text("↔  Chat Rescue",21,ink,true)); brand.Children.Add(Text("恢复两个人之间的聊天",12,muted)); DockPanel.SetDock(brand,Dock.Top);side.Children.Add(brand);
        var bottom=new StackPanel{Margin=new Thickness(23,20,15,25)};
        bottom.Children.Add(Link("使用帮助",ShowGuide));
        bottom.Children.Add(Link("打开备份与任务文件夹",delegate{OpenDirectory(work);}));
        bottom.Children.Add(Link("新建恢复任务",NewTask));
        bottom.Children.Add(Link("继续本机任务",LoadLocalTask));
        bottom.Children.Add(Link("导出任务到另一台电脑",ExportTask));
        bottom.Children.Add(Link("从另一台电脑导入任务",ImportTask));
        var extra=new StackPanel();
        extra.Children.Add(Link("导入已验证的账号资料",ImportAccounts));
        extra.Children.Add(Link("查看模拟测试结果",LoadSimulation));
        bottom.Children.Add(new Expander{Header="高级工具",Content=extra});
        bottom.Children.Add(Text(S(config,"build_label").Length>0?S(config,"build_label"):"0.6.1 · Windows 实验版",11,muted));
        bottom.Children.Add(Link("开源许可",delegate{OpenDirectory(Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"licenses"));}));DockPanel.SetDock(bottom,Dock.Bottom); side.Children.Add(bottom);
        nav=new StackPanel{Margin=new Thickness(12,0,12,0)}; side.Children.Add(nav);
        for(int i=0;i<3;i++){int index=i; steps[i]=Button((i+1)+"   "+titles[i],delegate{step=index;Render();});steps[i].HorizontalContentAlignment=HorizontalAlignment.Left;steps[i].Margin=new Thickness(0,0,0,10);steps[i].Padding=new Thickness(16,15,8,15); nav.Children.Add(steps[i]);}
        var right=new DockPanel(); Grid.SetColumn(right,1);shell.Children.Add(right);
        var top=new DockPanel{Margin=new Thickness(32,21,27,19)}; DockPanel.SetDock(top,Dock.Top);right.Children.Add(top);
        var refresh=Link("刷新状态",delegate{Run("正在刷新…",D("action","status"),AcceptStatus);});DockPanel.SetDock(refresh,Dock.Right);top.Children.Add(refresh);
        var history=Link("历史任务",LoadPlan);DockPanel.SetDock(history,Dock.Right);top.Children.Add(history);
        topStatus=Text("○ 正在检查环境",12,muted);top.Children.Add(topStatus);
        var foot=new StackPanel{Margin=new Thickness(32,10,32,22)};DockPanel.SetDock(foot,Dock.Bottom);right.Children.Add(foot);
        progress=new ProgressBar{Height=3,IsIndeterminate=true,Visibility=Visibility.Collapsed,Margin=new Thickness(0,0,0,10)};foot.Children.Add(progress);
        status=Text(message,13,muted);foot.Children.Add(status);
        var scroll=new ScrollViewer{VerticalScrollBarVisibility=ScrollBarVisibility.Auto,HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled};right.Children.Add(scroll);
        var body=new StackPanel{Margin=new Thickness(32,13,32,20)};scroll.Content=body;
        stepLabel=Text("",12,blue,true);body.Children.Add(stepLabel);title=Text("",30,ink,true);title.Margin=new Thickness(0,10,0,10);body.Children.Add(title);subtitle=Text("",14,muted);subtitle.Margin=new Thickness(0,0,0,24);body.Children.Add(subtitle);
        page=new StackPanel();body.Children.Add(page);
    }

    TextBlock Text(string value,double size,Brush color,bool bold=false) { return new TextBlock{Text=value,FontSize=size,Foreground=color,FontWeight=bold?FontWeights.SemiBold:FontWeights.Normal,TextWrapping=TextWrapping.Wrap,LineHeight=size*1.6,Margin=new Thickness(0,0,0,7)}; }
    Button Button(string label,Action action,bool primary=false) { var b=new Button{Content=label,Background=primary?blue:ColorBrush("#EDF2F8"),Foreground=primary?Brushes.White:ink}; b.Click+=delegate{action();};return b; }
    Button Link(string label,Action action) { var b=Button(label,action);b.Background=Brushes.Transparent;b.Foreground=muted;b.Padding=new Thickness(0,7,15,7);b.HorizontalAlignment=HorizontalAlignment.Left;return b; }
    StackPanel Card(Panel parent) { var content=new StackPanel();var border=new Border{Background=Brushes.White,BorderBrush=ColorBrush("#E2E8F1"),BorderThickness=new Thickness(1),CornerRadius=new CornerRadius(13),Padding=new Thickness(24),Margin=new Thickness(0,0,0,18),Child=content};parent.Children.Add(border);return content; }
    void Para(Panel p,string text){p.Children.Add(Text(text,14,muted));}
    void Heading(Panel p,string text){p.Children.Add(Text(text,18,ink,true));}
    StackPanel Row(Panel p){var r=new StackPanel{Orientation=Orientation.Horizontal,Margin=new Thickness(0,12,0,3)};p.Children.Add(r);return r;}
    void Details(Panel card,string label,UIElement content){
        card.Children.Add(new Expander{Header=label,Content=content,Margin=new Thickness(0,8,0,5)});
    }
    bool SameAccounts(){
        string root=S(accounts[0],"root"),owner=S(accounts[0],"owner");
        return (root.Length>0 && String.Equals(root,S(accounts[1],"root"),StringComparison.OrdinalIgnoreCase))
            || (owner.Length>0 && owner==S(accounts[1],"owner"));
    }
    string ReadHint(int index){
        if(!prepared)return "请先检查电脑微信。";
        if(S(accounts[index],"root").Length==0)return "先从上方列表选账号，找不到时点“选择微信文件夹”。";
        if(!DirectoryReady(index))return "这个文件夹无法读取，请检查上方提示。";
        if(SameAccounts())return "两边选了同一个账号，请更换其中一个。";
        if(!identityConfirmed)return "请勾选上方的双方授权确认。";
        if(index==1 && !sourceImport.Confirmed)return "请先勾选这段聊天已在电脑上备齐。";
        return "";
    }
    void InvalidatePlan(){plan=null;previewConfirmed=false;clientConfirmed=false;simulation=null;}
    void InvalidateAccount(int index){accountVerified[index]=false;accountReadErrors[index]="";sourceImport.Reset();identityConfirmed=false;InvalidatePlan();}
    void LoadPreviousAccounts(){var values=A(Get(previousSettings,"accounts"));if(values.Length!=2){SetStatus("没有上次账号选择，请选择本次来源与目标。");return;}for(int i=0;i<2;i++)accounts[i]=new Dictionary<string,object>(Obj(values[i]));accountReadErrors[0]=accountReadErrors[1]="";accountVerified[0]=accountVerified[1]=false;sourceImport.Reset();identityConfirmed=false;InvalidatePlan();SetStatus("已载入上次选择的路径；请重新核对本次来源和目标，读取后才可生成预览。");Render();}
    void SetStatus(string value,bool error=false){message=value;status.Text=value;status.Foreground=error?ColorBrush("#B84C45"):muted;}

    void ShowGuide(){MessageBox.Show(this,"1. 选两个账号。左边选误删聊天的人，右边选还保留聊天的人。一次只登录一个，先读谁都可以。请核对读出的昵称。\n\n2. 确认提供方的聊天已在电脑上备齐。退出电脑微信，点“生成恢复预览”。核对昵称、日期、将替换的条数和不导入的内容。\n\n3. 确认后恢复。请保留备份，在电脑微信中查看聊天，试着打开图片和视频。需要迁移到手机时，请在微信里另行操作。\n\n详细教程和换电脑的方法见程序目录 docs/windows-beginner-guide.md。","操作指南");}
    Dictionary<string,object> SelectedDirectory(int index){foreach(var c in candidates)if(String.Equals(S(c,"root"),S(accounts[index],"root"),StringComparison.OrdinalIgnoreCase))return c;return D();}
    bool DirectoryReady(int index){var c=SelectedDirectory(index);return !c.ContainsKey("complete")||B(c,"complete");}
    string AccountDirectoryStatus(int index){var c=SelectedDirectory(index);string state=S(c,"state");if(state=="missing_directory")return "路径已失效：请重新定位账号的 db_storage，历史昵称仅供参考。";if(state=="missing_databases"){var names=new List<string>();foreach(var value in A(Get(c,"missing_databases")))names.Add(Convert.ToString(value));return "目录缺库："+String.Join("、",names.ToArray())+"。请核对完整 db_storage，不会跳过缺库。";}if(state=="invalid_inventory")return "分片清单需检查："+S(c,"inventory_error");if(accountVerified[index])return "✓ 本次全部所需数据库与本人昵称已核验";if(A(Get(c,"nickname_hints")).Length>1)return "历史昵称提示不一致，请在详情核对路径并读取验证。";if(S(c,"nickname").Length>0||S(accounts[index],"nickname").Length>0)return "历史已识别，待本次核验；历史昵称不证明当前登录账号。";return S(accounts[index],"root").Length==0?"请选择账号。没有昵称时，可展开详情核对文件夹。":"首次使用，读取成功后会显示昵称。先核对账号文件夹。";}
    void SyncLabels(){for(int i=0;i<2;i++){string root=S(accounts[i],"root");if(root.Length==0)continue;var found=SelectedDirectory(i);if(found.Count==0){found=D("root",root,"owner",S(accounts[i],"owner"),"label","保留的账号路径 · 待核验","state","not_discovered","nickname",S(accounts[i],"nickname"));candidates.Add(found);}if(accountVerified[i]&&S(accounts[i],"nickname").Length>0){found["nickname"]=S(accounts[i],"nickname");found["nickname_hints"]=new object[]{S(accounts[i],"nickname")};found["label"]=S(accounts[i],"nickname")+" · 上次识别";}}}
    void ShowDirectoryGuide(){MessageBox.Show(this,"在电脑微信的设置里查看文件存储位置。\n\n点“选择微信文件夹”，选这个位置或里面的 xwechat_files。看到多个账号时，点选这次要用的账号。常用位置是“文档”下的 xwechat_files。\n\n也可以直接选具体账号的文件夹或 db_storage。首次可能只显示文件夹名，读取后请核对昵称。","在哪里找微信文件夹？");}

    void AcceptTask(Dictionary<string,object> value){taskId=S(value,"id");historyPlan=S(value,"history_plan");if(historyPlan.Length==0)historyPlan=S(value,"plan");var values=A(Get(value,"accounts"));for(int i=0;i<2;i++){accounts[i]=values.Length==2?new Dictionary<string,object>(Obj(values[i])):Account();accountVerified[i]=false;var errors=A(Get(value,"errors"));accountReadErrors[i]=errors.Length==2?Convert.ToString(errors[i]):"";var reports=A(Get(value,"failure_reports"));if(reports.Length==2&&Convert.ToString(reports[i]).Length>0)accountReadErrors[i]+="\n当前诊断报告："+Convert.ToString(reports[i]);}includeVoice=B(value,"include_voice");includeAttachments=B(value,"include_attachments");sourceImport.Reset();identityConfirmed=false;InvalidatePlan();SyncLabels();step=0;SetStatus("已打开任务。请重新选择并核对两个账号，原有备份和回执会保留。");Render();}
    void LoadLocalTask(){var f=new OpenFileDialog{Title="选择当前工作区 tasks 下的 task.json",Filter="任务索引|task.json",InitialDirectory=Path.Combine(work,"tasks")};if(f.ShowDialog(this)!=true)return;string id=new DirectoryInfo(Path.GetDirectoryName(f.FileName)).Name;Run("正在载入任务进度…",D("action","task-load","task_id",id),AcceptTask);}
    void ChooseRoot(int index){
        var dialog=new System.Windows.Forms.FolderBrowserDialog{Description="选择微信设置中的存储位置、xwechat_files 或账号文件夹",ShowNewFolderButton=false};
        if(dialog.ShowDialog()!=System.Windows.Forms.DialogResult.OK)return;
        Run("正在查找所选位置的账号…",D("action","browse-accounts","root",dialog.SelectedPath),delegate(Dictionary<string,object> value){
            var choices=A(Get(value,"choices"));
            if(choices.Length>0){
                var list=new ListBox{Margin=new Thickness(0,12,0,12),MaxHeight=240};
                foreach(var obj in choices){
                    var item=Obj(obj);
                    list.Items.Add(new ListBoxItem{Tag=item,Content=Text(S(item,"label")+"\n"+S(item,"root"),13,ink)});
                }
                var picker=new Window{Owner=this,Title=index==0?"选择恢复到的账号":"选择提供聊天的账号",Width=580,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner};
                var layout=new StackPanel{Margin=new Thickness(22)};picker.Content=layout;
                Heading(layout,"找到 "+choices.Length+" 个账号，请核对后选择");
                layout.Children.Add(list);
                var use=Button("使用选中的账号",delegate{picker.DialogResult=true;},true);
                use.IsEnabled=false;list.SelectionChanged+=delegate{use.IsEnabled=list.SelectedIndex>=0;};
                layout.Children.Add(use);
                if(picker.ShowDialog()!=true)return;
                value=Obj(((ListBoxItem)list.SelectedItem).Tag);
            }
            SelectRoot(index,value);
            SetStatus(AccountDirectoryStatus(index),!DirectoryReady(index));Render();
        });
    }
    void SelectRoot(int index,Dictionary<string,object> value){bool first=S(accounts[index],"root").Length==0;bool authorized=identityConfirmed,complete=sourceImport.Confirmed;bool same=S(accounts[index],"owner")==S(value,"owner");accounts[index]["root"]=S(value,"root");accounts[index]["owner"]=S(value,"owner");if(!same)accounts[index]["keys"]="";accounts[index]["nickname"]=S(value,"nickname");InvalidateAccount(index);if(first){identityConfirmed=authorized;if(index==0)sourceImport.Confirm(complete);}bool found=false;for(int n=0;n<candidates.Count;n++)if(String.Equals(S(candidates[n],"root"),S(value,"root"),StringComparison.OrdinalIgnoreCase)){candidates[n]=new Dictionary<string,object>(value);found=true;break;}if(!found)candidates.Add(new Dictionary<string,object>(value));SyncLabels();}

    void NewTask(){Run("正在建立独立任务…",D("action","task-new"),AcceptTask);}
    Dictionary<string,object> TaskSnapshot(){return D("action","task-save","task_id",taskId,"accounts",accounts,"errors",accountReadErrors,"include_voice",includeVoice,"include_attachments",includeAttachments);}
    void ExportTask(){if(taskId.Length==0){SetStatus("先读取一个账号或载入已有任务，才有可接续资料。",true);return;}if(MessageBox.Show(this,"接续目录可能包含双方密钥、聊天和整库原件，仅用于同一授权操作者换机，请私密保管。\n\n是否准备导出？","私人任务接续",MessageBoxButton.OKCancel)!=MessageBoxResult.OK)return;var dialog=new System.Windows.Forms.FolderBrowserDialog{Description="选择保存位置，工具会在其中新建一个独立接续目录"};if(dialog.ShowDialog()!=System.Windows.Forms.DialogResult.OK)return;Run("正在核对并复制当前任务…",D("action","task-export","task_id",taskId,"output",Path.Combine(dialog.SelectedPath,"ChatRescue-Task-"+DateTime.Now.ToString("yyyyMMdd-HHmmss")+"-"+Guid.NewGuid().ToString("N").Substring(0,6))),delegate(Dictionary<string,object> result){SetStatus("接续目录已生成："+S(result,"path")+"。请私密复制整个目录；换机后双方实库仍需重新核验。");OpenDirectory(S(result,"path"));});}
    void ImportTask(){var dialog=new System.Windows.Forms.FolderBrowserDialog{Description="选择含 transfer.json 的私人接续目录"};if(dialog.ShowDialog()!=System.Windows.Forms.DialogResult.OK)return;Run("正在核对接续目录的完整清单…",D("action","task-import","path",dialog.SelectedPath),AcceptTask);}

    void AcceptStatus(Dictionary<string,object> value) {
        environment=Obj(Get(value,"doctor"));work=S(value,"workspace");
        if(!loadedSettings){loadedSettings=true;previousSettings=Obj(Get(value,"settings"));identityConfirmed=false;}
        if(executable.Length==0)executable=S(value,"executable");
        candidates.Clear();foreach(var c in A(Get(value,"candidates")))candidates.Add(Obj(c));
        SyncLabels();for(int i=0;i<2;i++)if(!DirectoryReady(i)&&accountVerified[i]){accountVerified[i]=false;InvalidatePlan();}
        topStatus.Text=B(environment,"ready")?"● 本机运行环境已就绪":"○ 还有环境项目需要准备";topStatus.Foreground=B(environment,"ready")?teal:muted;
        if(step==0)SetStatus(prepared?"已刷新账号列表，请按实际账号选择。":"请检查本机微信，然后选择两个账号。");Render();
    }

    void Render() {
        string currentTitle=titles[step];
        if(title.Text!=currentTitle){
            var body=page.Parent as StackPanel;
            var scroll=body!=null?body.Parent as ScrollViewer:null;
            if(scroll!=null)scroll.ScrollToTop();
        }
        stepLabel.Text="第 "+(step+1)+" 步 / 共 3 步";title.Text=titles[step];subtitle.Text=subtitles[step];
        for(int i=0;i<3;i++){steps[i].Background=i==step?ColorBrush("#EAF0FF"):Brushes.Transparent;steps[i].Foreground=i==step?blue:muted;}
        page.Children.Clear();
        if(step==0){if(prepared)Login();Preparation();}else if(step==1){if(plan==null&&simulation==null)Reading();else Preview();}else{if(plan!=null&&S(plan,"state")=="ready")Preview();else Result();}
    }

    void Preparation(){
        var card=Card(page);
        if(prepared){
            Heading(card,"✓ 电脑微信已检查　"+checkedVersion);
            var settings=new StackPanel();
            Para(settings,executable+"\n备份和任务保存在 "+work);
            settings.Children.Add(Link("重新选择微信程序",delegate{prepared=false;InvalidatePlan();Render();}));
            Details(card,"查看程序和备份位置",settings);
        }else{
            Heading(card,"先检查电脑微信");
            Para(card,"使用这台电脑上已安装的官方微信。无需重装，检查时不会登录账号。");
            var path=new TextBox{Text=executable,IsReadOnly=S(config,"client_manifest").Length>0};
            path.TextChanged+=delegate{executable=path.Text;InvalidatePlan();};card.Children.Add(path);
            var buttons=Row(card);
            buttons.Children.Add(Button("检查并开始",delegate{
                if(String.IsNullOrWhiteSpace(executable)){SetStatus("没有找到电脑微信，请点“选择微信程序”，选择 Weixin.exe 或 WeChat.exe。",true);return;}
                Run("正在检查微信版本和签名…",D("action","prepare","executable",executable),delegate(Dictionary<string,object> r){
                    environment=Obj(Get(r,"doctor"));checkedVersion=S(Obj(Get(r,"app")),"file_version");prepared=B(environment,"ready");
                    SetStatus(prepared?(OfflineOnly()?"检查通过。请选择两边的账号，使用已有授权资料核验。":"检查通过。请选择两边的账号，每次只登录一个。"):"运行环境不完整，请完整解压最新版后重试。",!prepared);Render();
                });
            },true));
            if(!path.IsReadOnly)buttons.Children.Add(Button("选择微信程序",delegate{
                var f=new OpenFileDialog{Filter="微信程序|Weixin.exe;WeChat.exe"};
                if(f.ShowDialog(this)==true)path.Text=f.FileName;
            }));
            var checks=Obj(Get(environment??D(),"checks"));
            Details(card,"检查项目与版本要求",Text("请使用官方 64 位微信。已有授权资料可跨版本核验，实时读取仅支持 4.2.x.x。\n"+
                (B(checks,"supported_host")?"✓ ":"○ ")+"Windows 64 位    "+(B(checks,"python_3_14")?"✓ ":"○ ")+"Python 3.14    "+(B(checks,"sqlcipher")?"✓ ":"○ ")+"SQLCipher",13,muted));
            var note=Card(page);Heading(note,"开始前，请确认");
            Para(note,"两位账号本人都同意恢复。提供记录的一方需要在电脑微信里看到完整聊天。只有手机上有记录时，先用微信把聊天导入该账号的电脑。");
            Para(note,"恢复时会替换误删方与对方的整段单聊。请先备份，尤其是只有误删方还保留的消息。");
        }
        if(historyPlan.Length>0&&File.Exists(Path.Combine(historyPlan,"sync-plan.json")))
            card.Children.Add(Link("查看这个任务的预览与结果",delegate{Run("正在读取任务结果…",D("action","resume","plan",historyPlan),delegate(Dictionary<string,object> result){
                plan=result;step=S(plan,"state")=="ready"?1:2;clientConfirmed=B(plan,"client_confirmed");previewConfirmed=false;Render();
            });}));
    }

    void AccountCard(int index,Panel parent){
        SyncLabels();
        bool hasHint=AccountName(index)!=(index==0?"目标账号":"来源账号");var card=Card(parent);Heading(card,index==0?"恢复到谁的微信？":"谁还保留着聊天？");card.Children.Add(Text(!hasHint?(index==0?"误删记录的人":"提供记录的人"):(accountVerified[index]?"✓ ":"上次识别 · ")+AccountName(index),22,accountVerified[index]?(index==0?blue:teal):muted,true));
        Para(card,readingIndex==index?"读取中：正在验证全部必要数据库，完成后识别本人昵称…":AccountDirectoryStatus(index));
        if(accountReadErrors[index].Length>0)card.Children.Add(Text("读取未完成："+accountReadErrors[index],12,ColorBrush("#B84C45")));
        var combo=new ComboBox{Margin=new Thickness(0,8,0,8)};combo.Items.Add(new ComboBoxItem{Content="选择账号…",Tag=null});combo.SelectedIndex=0;
        foreach(var candidate in candidates){string label=S(candidate,"label");if(S(candidate,"root")==S(accounts[index],"root")&&hasHint&&DirectoryReady(index))label=AccountName(index)+(accountVerified[index]?" · 本次已核验":" · 待重新核验");var item=new ComboBoxItem{Content=label,Tag=candidate,ToolTip=S(candidate,"root")+"\n"+S(candidate,"owner")};combo.Items.Add(item);if(S(candidate,"root")==S(accounts[index],"root"))combo.SelectedItem=item;}
        combo.SelectionChanged+=delegate{var item=combo.SelectedItem as ComboBoxItem;if(item!=null&&item.Tag==null&&S(accounts[index],"root").Length>0){accounts[index]=Account();InvalidateAccount(index);Render();return;}if(item!=null&&item.Tag!=null){var selected=Obj(item.Tag);if(S(accounts[index],"root")!=S(selected,"root")){SelectRoot(index,selected);Render();}}};card.Children.Add(combo);
        var folderActions=Row(card);folderActions.Children.Add(Button("选择微信文件夹",delegate{ChooseRoot(index);}));folderActions.Children.Add(Button("去哪里找？",ShowDirectoryGuide));
        if(S(accounts[index],"root").Length>0){var details=new Expander{Header="账号详情（可选）",Margin=new Thickness(0,5,0,4)};details.Content=Text("昵称："+AccountName(index)+"\n状态："+AccountDirectoryStatus(index)+"\n目录身份候选（核验后确认）："+S(accounts[index],"owner")+"\n所选 db_storage："+S(accounts[index],"root"),11,muted);card.Children.Add(details);}
        string slot=index==0?"A":"B";
        var launch=Button("打开微信登录",delegate{Run("正在打开账号 "+slot+" 的原版微信…",D("action","launch","slot",slot,"a",accounts[0],"executable",executable),delegate(Dictionary<string,object> r){accountVerified[index]=false;if(index==1)sourceImport.Reset();InvalidatePlan();SetStatus(S(r,"instruction"));Render();});},true);launch.IsEnabled=prepared;if(!OfflineOnly())Row(card).Children.Add(launch);

        if(index==1) {
            Details(card,"聊天只在手机上？",Text(sourceImport.Reminder("B",false),13,muted));
            var history=new CheckBox{Content="这段聊天已在电脑上备齐",IsChecked=sourceImport.Confirmed,Margin=new Thickness(0,10,0,10)};
            history.Click+=delegate{sourceImport.Confirm(history.IsChecked==true);InvalidatePlan();Render();};card.Children.Add(history);
        }
        var advanced=new StackPanel();advanced.Children.Add(Link("导入已有密钥",delegate{var f=new OpenFileDialog{Filter="私有密钥清单|*.json"};if(f.ShowDialog(this)==true){accounts[index]["keys"]=f.FileName;InvalidateAccount(index);Render();}}));
        Para(advanced,"导入时请保留同目录的配套回执，例如 keys.json 与 keys.capture.json。");
        var read=Button(accountVerified[index]?"重新读取":(index==0?"读取误删方账号":"读取提供方账号"),delegate{Run("正在读取"+(index==0?"误删方":"提供方")+"的账号，请稍候…",D("action","capture","slot",slot,"account",accounts[index],"identity_confirmed",identityConfirmed,"source_history_confirmed",sourceImport.Confirmed,"executable",executable,"include_voice",includeVoice,"include_attachments",includeAttachments),delegate(Dictionary<string,object> r){accounts[index]=Obj(Get(r,"account"));accountVerified[index]=true;SyncLabels();InvalidatePlan();SetStatus((index==0?"已核对误删方：":"已核对提供方：")+AccountName(index)+"。读完两个账号后，请退出电脑微信，再生成恢复预览。");Render();});},true);string hint=ReadHint(index);read.IsEnabled=hint.Length==0;
        Row(card).Children.Add(read);
        if(!read.IsEnabled){
            card.Children.Add(Text(hint,13,ColorBrush("#89570B")));
            if(!identityConfirmed && authorization!=null && S(accounts[index],"root").Length>0)
                card.Children.Add(Link("回到授权确认",delegate{authorization.BringIntoView();authorization.Focus();}));
        }
        Details(card,"已有密钥？",advanced);
    }

    bool OfflineOnly(){return checkedVersion.Length>0 && !checkedVersion.StartsWith("4.2.",StringComparison.Ordinal);}
    void Login(){
        var card=Card(page);
        Heading(card,accountVerified[0]&&accountVerified[1]?"双方账号已核对":(OfflineOnly()?"保持电脑微信退出，分别核验两个账号":"一次登录一个账号，读完后退出微信再换另一个"));
        if(OfflineOnly()){
            Para(card,"微信 "+checkedVersion+" 可以核验已有授权资料。实时读取仅适用于 4.2.x.x，请使用下方“已有密钥？”并保持微信退出。");
        }
        var buttons=new WrapPanel();card.Children.Add(buttons);
        buttons.Children.Add(Link("刷新账号列表",delegate{Run("正在查找账号…",D("action","status"),AcceptStatus);}));
        if(A(Get(previousSettings,"accounts")).Length==2)buttons.Children.Add(Link("使用上次选择",LoadPreviousAccounts));
        var check=authorization=new CheckBox{Content="我已获得两个账号本人的授权",IsChecked=identityConfirmed,Margin=new Thickness(0,8,0,0)};
        check.Click+=delegate{identityConfirmed=check.IsChecked==true;InvalidatePlan();Render();};card.Children.Add(check);
        MediaOptions(card);
        var row=new Grid();row.ColumnDefinitions.Add(new ColumnDefinition());row.ColumnDefinitions.Add(new ColumnDefinition());page.Children.Add(row);
        for(int i=0;i<2;i++){var p=new StackPanel{Margin=new Thickness(i==0?0:9,0,i==0?9:0,0)};Grid.SetColumn(p,i);row.Children.Add(p);AccountCard(i,p);}
        var footer=Card(page);
        var next=Button("下一步，核对聊天记录 →",delegate{step=1;Render();},true);
        next.IsEnabled=CanPreview();
        if(!next.IsEnabled)Para(footer,PreviewHint());
        Row(footer).Children.Add(next);
    }
    bool CanPreview(){return prepared && !SameAccounts() && identityConfirmed && accountVerified[0] && accountVerified[1] && sourceImport.Confirmed;}
    string PreviewHint(){
        if(!prepared)return "请先检查电脑微信。";
        if(SameAccounts())return "请分别选择两个不同账号。";
        if(!identityConfirmed)return "请勾选双方授权确认。";
        if(!accountVerified[0]&&!accountVerified[1])return "请分别读取两个账号，先读谁都可以。";
        if(!accountVerified[0])return "还需要读取误删方账号。";
        if(!sourceImport.Confirmed)return "请确认提供方的聊天已在电脑上备齐。";
        return "还需要读取提供方账号。";
    }

    void Reading(){
        var card=Card(page);
        if(!CanPreview()){
            Heading(card,"还需要核对账号");Para(card,PreviewHint());
            Row(card).Children.Add(Button("返回选择账号",delegate{step=0;Render();},true));return;
        }
        Heading(card,AccountName(1)+"  →  "+AccountName(0));
        Para(card,"用 "+AccountName(1)+" 保留的聊天，替换 "+AccountName(0)+" 与对方的整段单聊。其他聊天不变。");
        Para(card,"请从微信菜单退出电脑微信，再生成预览。聊天多时需要一些时间，可以在窗口底部查看当前步骤。");
        var generate=Button("生成恢复预览",delegate{
            InvalidatePlan();
            Run("正在检查微信是否已退出…",D("action","plan","show_progress",true,"a",accounts[0],"b",accounts[1],"identity_confirmed",identityConfirmed,"source_history_confirmed",sourceImport.Confirmed,"include_voice",includeVoice,"include_attachments",includeAttachments),
                delegate(Dictionary<string,object> r){plan=r;historyPlan=S(r,"plan");step=1;SetStatus("请核对两边的账号和消息数量。确认恢复前不会修改微信。");Render();});
        },true);
        Row(card).Children.Add(generate);
        card.Children.Add(Link("返回更换账号或调整图片、视频和语音",delegate{step=0;Render();}));
    }

    string Summary(){
        if(plan==null)return "";
        var names=Obj(Get(plan,"accounts"));var dirs=Obj(Get(plan,"directions"));
        if(S(plan,"mode")=="replace-a-from-b"){
            var d=Obj(Get(dirs,"A"));int excluded=0;
            foreach(var value in Obj(Get(d,"excluded_system_messages")).Values)excluded+=Convert.ToInt32(value);
            return "提供记录 · "+S(Obj(Get(names,"B")),"nickname")+"  →  恢复到 · "+S(Obj(Get(names,"A")),"nickname")+
                "\n将导入 "+N(d,"added")+" 条，替换原来的 "+N(d,"removed")+" 条"+
                "\n不导入的消息中，系统提示 "+excluded+" 条，缺少消息编号 "+N(d,"excluded_missing_server_id")+" 条。";
        }
        var s=new StringBuilder();for(int i=0;i<2;i++){string slot=i==0?"A":"B";var d=Obj(Get(dirs,slot));s.AppendLine(S(Obj(Get(names,slot)),"nickname")+"：新增 "+N(d,"added")+"，去重 "+N(d,"skipped"));}return s.ToString();
    }
    bool RoutedPlan(){var d=Obj(Get(Obj(Get(plan,"directions")),"A"));return S(Obj(Get(d,"structure_check")),"state")=="matched"&&A(Get(d,"target_shard_imports")).Length>0;}
    void MediaOptions(Panel card){
        var options=new WrapPanel{Margin=new Thickness(0,10,0,2)};card.Children.Add(options);
        options.Children.Add(Text("同时恢复　",13,ink,true));
        var attachments=new CheckBox{Content="图片、视频和文件",IsChecked=includeAttachments,Margin=new Thickness(0,2,20,4)};
        attachments.Click+=delegate{includeAttachments=attachments.IsChecked==true;InvalidatePlan();Render();};options.Children.Add(attachments);
        var voice=new CheckBox{Content="语音（更改后需重读账号）",IsChecked=includeVoice,Margin=new Thickness(0,2,0,4)};
        voice.Click+=delegate{includeVoice=voice.IsChecked==true;accountVerified[0]=false;accountVerified[1]=false;InvalidatePlan();SetStatus("语音选项已改变，请重新读取双方账号。");Render();};options.Children.Add(voice);
        if(includeVoice||includeAttachments)Para(card,"请先确认提供方电脑能打开原文件。缺少的媒体会保留消息，预览中会列出数量。");
    }
    string AttachmentStateSummary(Dictionary<string,object> d){if(N(d,"attachment_state_skipped")==0)return "";var text=new StringBuilder("因未适配附件状态跳过本体："+N(d,"attachment_state_skipped")+" 条；对应消息条目保留，未恢复这些媒体本体。\n");foreach(var value in A(Get(d,"attachment_state_skip_details"))){var item=Obj(value);string kind=S(item,"kind")=="3"?"图片":S(item,"kind")=="43"?"视频":"文件";text.AppendLine((S(item,"side")=="source"?"来源":"目标")+kind+"：status="+S(item,"status")+"，upload_status="+S(item,"upload_status")+"，跳过 "+N(item,"count")+" 条");}return text.ToString();}
    string MediaSummary(){
        var d=Obj(Get(Obj(Get(plan,"directions")),"A"));
        if(!B(d,"media_experimental"))return "本次仅导入消息条目，未启用媒体本体恢复。";
        var text=new StringBuilder("可恢复的媒体文件　图片 "+(N(d,"image_added")+N(d,"image_repaired"))+"，视频 "+(N(d,"video_added")+N(d,"video_repaired"))+"，语音 "+(N(d,"voice_added")+N(d,"voice_repaired"))+"，文件 "+(N(d,"file_added")+N(d,"file_repaired"))+"。\n");
        var labels=new Dictionary<string,string>{{"image_unsupported","图片格式不支持"},{"video_unsupported","视频格式不支持"},{"image_source_unavailable","缺少原图"},{"image_key_unavailable","无法验证原图"},{"image_target_unavailable","无法确认目标图片格式或加密条件"},{"video_source_unavailable","缺少视频"},{"file_source_unavailable","缺少文件"},{"file_metadata_unavailable","文件说明无法识别"},{"voice_source_unavailable","缺少原语音或格式不支持"},{"voice_target_unavailable","无法确定语音存放位置"}};
        foreach(var item in labels)if(N(d,item.Key)>0)text.AppendLine(item.Value+"，已跳过 "+N(d,item.Key)+" 条，消息仍保留。");
        text.Append(AttachmentStateSummary(d));text.Append("请在恢复后用微信打开或播放，手机需另行迁移。");
        return text.ToString();
    }
    string RoutingSummary(){var d=Obj(Get(Obj(Get(plan,"directions")),"A"));if(!RoutedPlan())return "此旧计划缺少结构与分片验证，请用新版重新生成预览。";var text=new StringBuilder("A/B 必需结构及候选会话字段、索引核对通过。\n");foreach(var value in A(Get(d,"target_shard_imports"))){var item=Obj(value);var epoch=new DateTime(1970,1,1,0,0,0,DateTimeKind.Utc);text.AppendLine(S(item,"path")+"：导入 "+N(item,"imported")+" 条，"+epoch.AddSeconds(Convert.ToDouble(Get(item,"first_timestamp"))).ToLocalTime().ToString("yyyy-MM-dd")+" 至 "+epoch.AddSeconds(Convert.ToDouble(Get(item,"last_timestamp"))).ToLocalTime().ToString("yyyy-MM-dd"));}text.Append("仅清理此会话失效的搜索范围；微信搜索重建与实际显示仍待验收。");return text.ToString();}
    string StateLabel(string value){switch(value){case "ready":return "候选已验证，等待本人确认";case "applied":return "应用完成";case "partial":return "部分完成，请查看各侧回执";case "interrupted":return "可能中断，禁止重复应用";case "failed":return "未完成，请保留回执";case "undone":return "已撤回";default:return "需要核对本机回执";}}
    void Preview(){
        if(simulation!=null){var c=Card(page);Heading(c,"隔离模拟报告 · 不应用真实账号");Para(c,"这是此前实验的回执，不能作为真实账号的应用预览。");var r=Row(c);r.Children.Add(Text(N(simulation,"added")+" 条恢复       "+N(simulation,"skipped")+" 条重复去重",25,blue,true));Para(c,"原始空白目标："+(B(simulation,"empty_target_uninitialized")?"缺少消息身份映射，直接恢复被拒绝":"请查看私有报告"));Para(c,"实验副本完成初始化后验证通过。"+(B(simulation,"originals_unchanged")?"报告中的原库哈希核对一致。":"原库哈希尚未验证，请查看私有报告。")+"电脑显示与手机迁移未验收。");Row(c).Children.Add(Button("返回读取真实账号",delegate{simulation=null;step=0;Render();},true));return;}
        if(plan==null){var c=Card(page);Heading(c,"还没有可应用的恢复预览");Para(c,"先读取两个账号并生成候选，或载入已有的任务目录。");Row(c).Children.Add(Button("返回读取聊天",delegate{step=0;Render();},true));Row(c).Children.Add(Button("载入历史任务",LoadPlan));return;}
        var card=Card(page);Heading(card,"这次将恢复的聊天");card.Children.Add(Text(Summary(),22,blue,true));Para(card,S(plan,"mode")=="replace-a-from-b"?"这会替换整段聊天。如果某条消息只有误删方还保留着，它也会被移除。提供方及其他聊天不变，原件保存在本机。":"这是旧版双向任务，仅供查看；本版请重新生成 B → A 替换预览。");Para(card,"当前任务状态："+StateLabel(S(plan,"state")));if(B(plan,"history_only"))Para(card,"这是迁入的历史预览，仅供查看；请返回第一步重新核验，生成新预览。旧应用或中断任务应保留并新建任务。");Para(card,"任务与原件目录："+S(plan,"plan"));
        if(step==1){
            Para(card,MediaSummary());Details(card,"查看各段聊天的日期与数量",Text(RoutingSummary(),13,muted));
            if(S(plan,"state")=="ready"&&!B(plan,"history_only"))Row(card).Children.Add(Button("已核对，下一步确认恢复 →",delegate{step=2;Render();},true));
            else if(S(plan,"state")!="ready")Row(card).Children.Add(Button("查看结果回执",delegate{step=2;Render();},true));
            Row(card).Children.Add(Button("打开任务与原件目录",delegate{OpenDirectory(S(plan,"plan"));}));
            return;
        }
        Para(card,"请保持电脑微信退出。确认后只会写入误删方的账号。");
        var check=new CheckBox{Content="我已核对双方昵称、条数和日期，同意替换这段聊天",IsChecked=previewConfirmed,Margin=new Thickness(0,14,0,12)};
        var apply=Button("确认恢复这段聊天",Apply,true);apply.IsEnabled=!B(plan,"history_only") && previewConfirmed && S(plan,"state")=="ready" && S(plan,"mode")=="replace-a-from-b"&&RoutedPlan();
        check.Click+=delegate{previewConfirmed=check.IsChecked==true;apply.IsEnabled=!B(plan,"history_only")&&previewConfirmed&&S(plan,"state")=="ready"&&S(plan,"mode")=="replace-a-from-b"&&RoutedPlan();};card.Children.Add(check);Row(card).Children.Add(apply);Row(card).Children.Add(Button("打开任务目录",delegate{OpenDirectory(S(plan,"plan"));}));
        if(S(plan,"state")!="ready")Row(card).Children.Add(Button("查看结果回执",delegate{step=2;Render();},true));
    }

    void Apply(){
        if(plan==null || B(plan,"history_only") || !previewConfirmed || S(plan,"state")!="ready" || S(plan,"mode")!="replace-a-from-b"||!RoutedPlan())return;
        string text=Summary()+"\n原件保留在："+S(plan,"plan")+"\n\n请保持电脑微信退出。确认替换这段聊天？";
        if(MessageBox.Show(this,text,"确认恢复",MessageBoxButton.OKCancel,MessageBoxImage.Question)!=MessageBoxResult.OK)return;
        Run("正在核对备份并恢复聊天，请保持微信退出…",D("action","apply","plan",S(plan,"plan"),"plan_hash",S(plan,"plan_hash"),"confirmed",true),delegate(Dictionary<string,object> result){plan["state"]=S(result,"state");step=2;SetStatus(S(result,"state")=="applied"?"已写入电脑。请打开微信，核对这段聊天。":"请查看各侧回执，不能视为双方全部成功。");Render();});
    }

    void Result(){
        var card=Card(page);Heading(card,"恢复结果");
        Para(card,plan==null?"数据库：尚未载入真实任务回执":"数据库状态："+StateLabel(S(plan,"state")));Para(card,clientConfirmed?"电脑显示：本人已确认":"电脑显示：尚未由本人确认");Para(card,"手机迁移：未验收 · 不会自动同步到手机");
        Para(card,"请先保留备份。电脑微信显示和手机迁移需要分别核对。");
        if(plan!=null&&S(plan,"state")=="applied"){
            Para(card,"请登录接收记录的电脑微信，打开这段聊天，检查日期、内容和收发方向，试着打开图片和视频。");
            Para(card,"想放回手机？核对无误后，在电脑微信的聊天记录管理中选择导出聊天记录，按微信提示迁移到自己的手机。");
        }else if(plan!=null&&(S(plan,"state")=="interrupted"||S(plan,"state")=="needs_receipt_review")){
            Para(card,"请保持微信退出，先查看任务回执和原件。不要重复恢复。");
        }
        var confirm=Button("我已在电脑微信逐项核对",delegate{if(plan==null)return;Run("正在记录本人的电脑验收…",D("action","confirm-client","plan",S(plan,"plan"),"plan_hash",S(plan,"plan_hash"),"confirmed",true),delegate{clientConfirmed=true;SetStatus("已记录本人电脑显示确认；手机迁移仍未验收。");Render();});},true);confirm.IsEnabled=plan!=null&&!B(plan,"history_only")&&S(plan,"state")=="applied"&&!clientConfirmed;Row(card).Children.Add(confirm);
        if(plan!=null)Row(card).Children.Add(Button("查看本次备份和报告",delegate{OpenDirectory(S(plan,"plan"));}));
        if(plan!=null && !B(plan,"history_only") && S(plan,"state")=="applied")Row(card).Children.Add(Button("撤回本次替换",delegate{if(MessageBox.Show(this,"仅在两个账号都没有新消息或数据库变化时允许撤回。撤回前还会保存当前原件。\n\n确认撤回这份任务？\n"+Summary(),"确认撤回",MessageBoxButton.OKCancel,MessageBoxImage.Question)!=MessageBoxResult.OK)return;Run("正在核对后续变化并撤回…",D("action","undo","plan",S(plan,"plan"),"plan_hash",S(plan,"plan_hash"),"confirmed",true),delegate(Dictionary<string,object> result){plan["state"]=S(result,"state");clientConfirmed=false;SetStatus("已撤回本次替换，请保留撤回前原件并检查微信。");Render();});}));
    }

    void ImportAccounts(){var f=new OpenFileDialog{Filter="已验证账号任务|verified-accounts.json|JSON 文件|*.json"};if(f.ShowDialog(this)!=true)return;Run("正在核对账号取钥回执…",D("action","import-accounts","path",f.FileName),delegate(Dictionary<string,object> result){var values=A(Get(result,"accounts"));for(int i=0;i<2;i++){accounts[i]=Obj(values[i]);bool exists=false;foreach(var c in candidates)if(S(c,"root")==S(accounts[i],"root"))exists=true;if(!exists)candidates.Add(D("root",S(accounts[i],"root"),"owner",S(accounts[i],"owner"),"label",AccountName(i)));}accountVerified[0]=accountVerified[1]=false;sourceImport.Reset();identityConfirmed=false;InvalidatePlan();step=0;SetStatus(S(result,"instruction"));Render();});}
    void LoadSimulation(){var f=new OpenFileDialog{Filter="隔离模拟回执|simulation-report.json|JSON 文件|*.json"};if(f.ShowDialog(this)!=true)return;Run("正在读取隔离模拟报告…",D("action","simulation-report","path",f.FileName),delegate(Dictionary<string,object> result){simulation=result;plan=null;step=1;SetStatus("当前为隔离测试结果，不能应用到真实账号。");Render();});}
    void AcceptHistoricalPlan(Dictionary<string,object> result){var task=Obj(Get(result,"task"));AcceptTask(task);plan=Obj(Get(result,"view"));historyPlan=S(plan,"plan");simulation=null;previewConfirmed=false;clientConfirmed=B(plan,"client_confirmed");step=1;SetStatus(taskId.Length>0?"已载入历史预览并关联独立任务，请核对回执状态。":"当前查看工作区外的独立历史预览；导出接续暂不可用，请通过原工作区的任务索引继续。");Render();}
    void LoadPlan(){var dialog=new System.Windows.Forms.FolderBrowserDialog{Description="选择含 sync-plan.json 的任务目录"};if(dialog.ShowDialog()!=System.Windows.Forms.DialogResult.OK)return;Run("正在载入历史回执…",D("action","task-from-plan","plan",dialog.SelectedPath),AcceptHistoricalPlan);}

    void OpenDirectory(string path){if(Directory.Exists(path))Process.Start(new ProcessStartInfo(path){UseShellExecute=true});}

    static readonly Dictionary<string,string> Stages=new Dictionary<string,string>{
        {"stage:backup_B","正在备份提供方的记录"},{"stage:backup_A","正在备份误删方的记录"},
        {"stage:structure","正在核对两边的记录格式"},{"stage:routing","正在核对聊天时间和分片"},
        {"stage:messages","正在核对消息和收发方向"},{"stage:resources","正在整理消息与文件的对应关系"},
        {"stage:media","正在检查本机媒体文件"},{"stage:candidate","正在生成恢复副本"},{"stage:verify","正在核对副本和备份"}
    };
    volatile string activeStage="";
    async void Run(string label,Dictionary<string,object> request,Action<Dictionary<string,object>> complete){
        if(busy)return;busy=true;
        activeStage=label;
        var elapsed=Stopwatch.StartNew();
        var ticker=new System.Windows.Threading.DispatcherTimer{Interval=TimeSpan.FromSeconds(1)};
        if(B(request,"show_progress")){
            ticker.Tick+=delegate{SetStatus(activeStage+"    已用时 "+(int)elapsed.Elapsed.TotalMinutes+" 分 "+elapsed.Elapsed.Seconds+" 秒。请保持微信退出。");};
            ticker.Start();
        }
        shell.IsEnabled=false;progress.Visibility=Visibility.Visible;SetStatus(label);if(S(request,"action")=="capture"){readingIndex=S(request,"slot")=="B"?1:0;Render();}
        try{
            string action=S(request,"action");
            if((action=="capture"||action=="plan")&&taskId.Length==0){var created=await Task.Run(delegate{return Backend(D("action","task-new"));});taskId=S(created,"id");}
            if(taskId.Length>0&&(action=="capture"||action=="plan"||action=="task-export")){request["task_id"]=taskId;await Task.Run(delegate{return Backend(TaskSnapshot());});}
            var result=await Task.Run(delegate{return Backend(request);});ticker.Stop();if(S(request,"action")=="capture"){readingIndex=-1;accountReadErrors[S(request,"slot")=="B"?1:0]="";}complete(result);
            if(S(request,"action")=="capture" || S(request,"action")=="import-accounts"){
                try{await Task.Run(delegate{return Backend(D("action","save-settings","executable",executable,"accounts",accounts));});}
                catch{SetStatus(message+"（账号路径设置暂未保存，任务回执保留。）",true);}
            }
        }
        catch(Exception error){ticker.Stop();SetStatus(error.Message,true);readingIndex=-1;if(S(request,"action")=="capture"){int index=S(request,"slot")=="B"?1:0;accountReadErrors[index]=error.Message;accountVerified[index]=false;InvalidatePlan();Render();}if(plan!=null&&S(request,"action")=="apply"){plan["state"]="needs_receipt_review";step=2;Render();}}
        {
            if(taskId.Length>0&&(S(request,"action")=="capture"||S(request,"action")=="plan")){
                try{await Task.Run(delegate{return Backend(TaskSnapshot());});}catch{SetStatus(message+"（任务索引保存失败，已有回执保留，请打开工作区。）",true);}
            }
            busy=false;shell.IsEnabled=true;progress.Visibility=Visibility.Collapsed;
        }
    }

    protected virtual Dictionary<string,object> Backend(Dictionary<string,object> request){
        var start=new ProcessStartInfo(S(config,"python"),"-B -m chat_rescue.windows_backend"){WorkingDirectory=S(config,"repository"),UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8};
        start.EnvironmentVariables["PYTHONUTF8"]="1";start.EnvironmentVariables["SQLCIPHER_LIBRARY"]=S(config,"sqlcipher");
        if(S(config,"client_manifest").Length>0){start.EnvironmentVariables["CHAT_RESCUE_CLIENT_MANIFEST"]=S(config,"client_manifest");start.EnvironmentVariables["CHAT_RESCUE_CLIENT_SHA256"]=S(config,"client_manifest_sha256");}
        if(S(config,"workspace").Length>0)start.EnvironmentVariables["CHAT_RESCUE_WORKSPACE"]=S(config,"workspace");
        using(var process=Process.Start(start)){
            bool show=B(request,"show_progress");
            process.ErrorDataReceived+=delegate(object sender,DataReceivedEventArgs args){
                string text;if(show && args.Data!=null && Stages.TryGetValue(args.Data,out text))activeStage=text;
            };
            process.BeginErrorReadLine();process.StandardInput.Write(BackendTransport.EscapeJsonForPipe(json.Serialize(request)));process.StandardInput.Close();string output=process.StandardOutput.ReadToEnd();process.WaitForExit();
            Dictionary<string,object> response;try{response=Obj(json.DeserializeObject(output));}catch{throw new Exception("后端没有返回有效回执，请保留本机任务目录；不要重复应用。");}
            if(!B(response,"ok"))throw new Exception(S(response,"error"));return Obj(Get(response,"result"));
        }
    }

    [STAThread] public static void Main(){try{new Application().Run(new Wizard());}catch(Exception error){MessageBox.Show("Chat Rescue 无法启动："+error.Message,"启动失败");}}
}}
