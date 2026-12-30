"""Translate remaining display-only controls in the Chinese 1.4.1 client."""
import json


def display(expression, names):
    values=json.dumps(names,ensure_ascii=False,separators=(',',':'))
    return '((value)=>({__proto__:null,...'+values+'})[value]??value)('+expression+')'


DETAILS='2dzfax1ha3rhl.js'
KNOWLEDGE='0h26guanv1ra-.js'
BANK='1bw_5o_4nx688.js'
BT=chr(96)
PERIODS={'1d':'1 天','7d':'7 天','30d':'30 天','90d':'90 天','all':'全部'}
GRAPH_LABEL='className:'+BT+'text-xs capitalize $'+'{eD.has(e)?"text-foreground":"text-muted-foreground line-through"}'+BT+',children:'


def button_label(prefix,selected,expression):
    return (prefix+' $'+'{'+selected+'===e?"bg-background text-foreground shadow-sm":'
        '"text-muted-foreground hover:text-foreground"}'+BT+',children:'+expression+'},e))')


RULES={
    DETAILS:[
        (GRAPH_LABEL+'e})',GRAPH_LABEL+display('e',{'semantic':'语义','temporal':'时间','entity':'实体','causal':'因果'})+'})',1),
        (button_label('tabular-nums','o','e'),button_label('tabular-nums','o',display('e',PERIODS)),1),
        (button_label('transition-all','p','e'),button_label('transition-all','p',display('e',{'world':'世界','experience':'经历'})),1),
        ('children:"none"','children:"无"',1),
        ('value:"low",children:"low"','value:"low",children:"低"',1),
        ('value:"mid",children:"mid"','value:"mid",children:"中"',1),
        ('value:"high",children:"high"','value:"high",children:"高"',1),
        ("placeholder:'e.g., [", "placeholder:'例如 [",1),
        ('placeholder:"property"','placeholder:"属性名称"',1),
        ('children:[w(t)," Items"]','children:[w(t)," 项"]',1),
        ('children:[e.length," Items"]','children:[e.length," 项"]',2),
        ('children:[w(e)," Items"]','children:[w(e)," 项"]',3),
        ('e.options.footnoteLabel||"Footnotes"','e.options.footnoteLabel||"脚注"',1),
        ('return"Back to reference "+','return"返回引用 "+',1),
        ('t.message:"Copy to clipboard: #{key}, Enter"','t.message:"复制到剪贴板，请按 #{key}，然后按回车"',1),
        ('return"Schema must be a JSON object."','return"结构定义必须是 JSON 对象。"',1),
        ("return'Schema must be an object schema (its \"type\" must be \"object\").'",
         "return'结构定义必须是对象结构，type 字段必须为 object。'",1),
        ('return"Schema must define a non-empty \'properties\' object."',
         'return"结构定义必须包含非空的 properties 属性对象。"',1),
        ('return"Schema must define at least one property."','return"结构定义至少需要一个属性。"',1),
        ('return'+BT+"Property '${e}' must be an object."+BT,
         'return'+BT+'属性“${e}”必须是对象。'+BT,1),
        ('return'+BT+"Property '${e}' has unsupported type '${String(n)}'."+BT,
         'return'+BT+'属性“${e}”使用了不支持的类型“${String(n)}”。'+BT,1),
        ('return"\'required\' must be a list of property names."',
         'return"required 字段必须是属性名称列表。"',1),
        ('return'+BT+'\'required\' references unknown properties: ${t.join(", ")}.'+BT,
         'return'+BT+'required 字段引用了未知属性 ${t.join("、")}。'+BT,1),
        ('children:w.map(e=>(0,r.jsx)(v.T,{value:e,children:e},e))',
         'children:w.map(e=>(0,r.jsx)(v.T,{value:e,children:'+display('e',{
             'string':'文本','number':'数字','integer':'整数','boolean':'布尔值','object':'对象','array':'数组'})+'},e))',1),
    ],
    KNOWLEDGE:[
        ('children:[Math.round(t),"ms"]','children:[Math.round(t)," 毫秒"]',1),
        (button_label('tabular-nums','m','e'),button_label('tabular-nums','m',display('e',PERIODS)),1),
    ],
    BANK:[('p("directiveSaved",{name:ey})','p("directiveSaved",{name:"通用反馈"})',1)],
}

# These are UI prose in the locally added settings panel, never protocol fields.
SETTINGS_LABELS={
    '检查 API Key 和':'检查接口密钥和','提供新 API Key':'提供新接口密钥',
    '权限与 Chat Completions 兼容性':'权限与对话接口兼容性',
    'LLM 设置':'大模型设置','LLM 全局设置':'大模型全局设置','API Key':'接口密钥',
    '4096 tokens':'4096 个词元','模型 ID':'模型标识','手动输入 ID':'手动输入标识',
    'Chat Completions 兼容性':'对话接口兼容性',
}


def render(bundle,data):
    text=data.decode('utf8')
    for old,new,count in RULES.get(bundle,()):
        old_count,new_count=text.count(old),text.count(new)
        if old_count==0 and new_count==count:continue
        if old_count!=count or new_count:
            raise ValueError('Unsupported Chinese UI anchor in '+bundle+' '+old[:70])
        text=text.replace(old,new)
    return text.encode('utf8')
