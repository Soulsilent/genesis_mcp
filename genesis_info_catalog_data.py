# -*- coding: utf-8 -*-
"""Genesis INFO 内定变量目录（数据源）。

数据结构整理自历史 Genesis INFO 字段说明，并补充本机 Genesis 10.05 现场验证差异。
中文说明保留为可搜索的原文，每个条目同时提供英文对照（`description_en` / `path_en`）。

这份模块只放数据，不依赖网络或 Genesis；`genesis_info_catalog.py` 负责查询与本地化逻辑。
"""

from __future__ import annotations

from typing import Any

SOURCE = {
    "kind": "built-in hint catalog",
    "scope": "Genesis INFO data categories and variables",
    "note": "Hint only, not a whitelist; Genesis 10.05 may expose more fields than this catalog.",
}

# 历史资料中出现的拼写错误 -> 正确的数据类别名
ERRATA_ALIASES = {
    "CHICKS_LIST": "CHECKS_LIST",
    "LAYER_LIST": "LAYERS_LIST",
    "FROMS_LIST": "FORMS_LIST",
}

USAGE_NOTES = [
    "INFO 输出是 shell 变量赋值语句：set g<类别><参数> = '值' 或 ('值1' '值2')。",
    "变量命名规则：g + 数据类别（大写）+ 参数名（小写，允许下划线），例如 gROWlayer_type、gTOOLdrill_size。",
    "csh 数组下标从 1 开始，长度用 $#变量名；MCP 返回的 JSON 数组从 0 开始。",
    "-o action=n 用于 check，n 是 checklist 中的序号，可先用 -d CHECKS_LIST 取列表。",
    "-o break_sr / select / break_feat 影响 FEATURES 类查询的展开方式。",
    "大层 FEATURES 输出可达数百 KB，建议配合 -o select 或分层读取。",
    "未知的 -d/-p 值在 Genesis 10.05 上可能仍然有效；本目录命中不了时只告警、不阻断。",
]

USAGE_NOTES_EN = [
    "INFO output is shell variable assignment syntax: set g<category><param> = 'value' or ('value1' 'value2').",
    "Variable naming: g + data category (upper case) + parameter name (lower case, underscores allowed), e.g. gROWlayer_type, gTOOLdrill_size.",
    "csh array indexes start at 1 and the length is $#variable; JSON arrays returned by MCP start at 0.",
    "-o action=n is used for checks; n is the index in the checklist, which can be listed first with -d CHECKS_LIST.",
    "-o break_sr / select / break_feat control how FEATURES-style queries are expanded.",
    "FEATURES output for a large layer can reach hundreds of KB; use -o select or read it layer by layer.",
    "Unknown -d/-p values may still work on Genesis 10.05; a catalog miss only produces a warning and never blocks the call.",
]

# ---------------------------------------------------------------------------
# ENTITIES: 实体 -> 数据类别清单
# category = {"name", "params", "options", "description", "description_en", "kind", "live"}
#   kind: "vars"（输出 set gVAR 变量，默认）或 "text"（自由文本/表格输出）
#   live: True 表示现场 10.05 实测可用但不在历史资料的表 4-1 中
# ---------------------------------------------------------------------------
ENTITIES: list[dict[str, Any]] = [
    {
        "name": "root",
        "description": "根实体（数据库根，无需 -e 路径）", "description_en": "Root entity (database root, no -e path needed)",
        "path": "无（root 为最高目录）",
        "path_en": "none (root is the top-level directory)",
        "example": "-t root",
        "categories": [
            {"name": "EXISTS", "params": [], "options": ["JOBS_LIST"], "description": "根级存在性查询；带 JOBS_LIST 选项时给出料号清单", "description_en": "Root-level existence query; with the JOBS_LIST option it returns the job list"},
            {"name": "JOBS_LIST", "params": [], "options": [], "description": "料号清单（返回 gJOBS_LIST）", "description_en": "Job list (returns gJOBS_LIST)", "live": True},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "根级属性", "description_en": "Root-level attributes"},
        ],
    },
    {
        "name": "job",
        "description": "料号 Job", "description_en": "Job (part number)",
        "path": "$JOB",
        "example": "-t job -e <job>",
        "categories": [
            {"name": "STEPS_LIST", "params": [], "options": [], "description": "Step 列表（gSTEPS_LIST）", "description_en": "Step list (gSTEPS_LIST)"},
            {"name": "SYMBOLS_LIST", "params": [], "options": ["with_dep"], "description": "Symbol 列表；with_dep 控制是否含依赖项", "description_en": "Symbol list; with_dep controls whether dependencies are included"},
            {"name": "WHEELS_LIST", "params": [], "options": [], "description": "Wheel 列表", "description_en": "Wheel list"},
            {"name": "MATRIX_LIST", "params": [], "options": [], "description": "Matrix 列表", "description_en": "Matrix list"},
            {"name": "STACKUPS_LIST", "params": [], "options": [], "description": "叠板列表", "description_en": "Stackup list"},
            {"name": "TEMPLATES_LIST", "params": [], "options": [], "description": "模板列表", "description_en": "Template list"},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "属性名与值（gATTRname / gATTRval）", "description_en": "Attribute names and values (gATTRname / gATTRval)"},
            {"name": "FORMS_LIST", "params": [], "options": [], "description": "Form 列表", "description_en": "Form list"},
            {"name": "FLOWS_LIST", "params": [], "options": [], "description": "Flow 列表", "description_en": "Flow list"},
            {"name": "CHANGES", "params": [], "options": [], "description": "已修改未保存的内容", "description_en": "Contents modified but not saved", "kind": "text"},
            {"name": "IS_CHANGED", "params": [], "options": [], "description": "是否有未保存修改（yes/no）", "description_en": "Whether there are unsaved changes (yes/no)"},
            {"name": "EXISTS", "params": [], "options": [], "description": "料号是否存在", "description_en": "Whether the job exists"},
        ],
    },
    {
        "name": "step",
        "description": "Step", "description_en": "Step",
        "path": "$JOB/<step>",
        "example": "-t step -e <job>/<step>",
        "categories": [
            {"name": "DATUM", "params": ["x", "y"], "options": [], "description": "基准点坐标（gDATUMx / gDATUMy）", "description_en": "Datum point coordinates (gDATUMx / gDATUMy)"},
            {"name": "LIMITS", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "Step 内容坐标范围", "description_en": "Coordinate extents of the Step content"},
            {"name": "NUM_SR", "params": [], "options": [], "description": "拼版（SR）种类数量", "description_en": "Number of step-and-repeat (SR) types"},
            {"name": "SR", "params": ["step", "xa", "ya", "dx", "dy", "nx", "ny", "angle", "mirror", "flip", "xmin", "ymin", "xmax", "ymax"], "options": [], "description": "拼版信息：源 Step、基准点、阵列间距/数量、角度、镜像、范围", "description_en": "Step-and-repeat information: source Step, datum, array pitch/count, angle, mirror, extents"},
            {"name": "SR_LIMITS", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "拼版整体坐标范围", "description_en": "Overall coordinate extents of the step-and-repeat"},
            {"name": "NUM_REPEATS", "params": [], "options": [], "description": "拼版内的重复数量", "description_en": "Number of repeats inside the step-and-repeat"},
            {"name": "REPEAT", "params": ["step", "xa", "ya", "angle", "mirror", "flip", "xmin", "ymin", "xmax", "ymax"], "options": [], "description": "每个 PCS 的排版信息", "description_en": "Placement information for each PCS"},
            {"name": "PROF_LIMITS", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "Profile 坐标范围", "description_en": "Profile coordinate extents"},
            {"name": "PROF", "params": [], "options": [], "description": "Profile 逐点数据", "description_en": "Profile point-by-point data", "kind": "text"},
            {"name": "ACTIVE_AREA", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "有效图形区域", "description_en": "Active graphics area"},
            {"name": "PROF_LENGTH", "params": [], "options": [], "description": "Profile 总长度", "description_en": "Total profile length"},
            {"name": "LAYERS_LIST", "params": [], "options": [], "description": "层列表（gLAYERS_LIST）", "description_en": "Layer list (gLAYERS_LIST)"},
            {"name": "CHECKS_LIST", "params": [], "options": [], "description": "分析（Check）列表（gCHECKS_LIST）", "description_en": "Analysis (Check) list (gCHECKS_LIST)"},
            {"name": "NETS_LIST", "params": [], "options": [], "description": "网络列表", "description_en": "Net list"},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "Step 属性", "description_en": "Step attributes"},
            {"name": "ETSETS_LIST", "params": [], "options": [], "description": "测试点（etset）列表", "description_en": "Test point (etset) list"},
            {"name": "IS_CHANGED", "params": [], "options": [], "description": "是否有未保存修改", "description_en": "Whether there are unsaved changes"},
        ],
    },
    {
        "name": "symbol",
        "description": "Symbol 符号", "description_en": "Symbol",
        "path": "$JOB/<symbol>",
        "example": "-t symbol -e <job>/<symbol>",
        "categories": [
            {"name": "LIMITS", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "Symbol 坐标范围", "description_en": "Symbol coordinate extents"},
            {"name": "FILL", "params": ["dx", "dy"], "options": [], "description": "填充间距（gFILLdx / gFILLdy）", "description_en": "Fill pitch (gFILLdx / gFILLdy)"},
            {"name": "SYMS_HIST", "params": ["symbol", "line", "pad", "arc"], "options": [], "description": "各 Symbol 的线/焊盘/圆弧统计", "description_en": "Line/pad/arc counts for each Symbol"},
            {"name": "FEAT_HIST", "params": ["line", "pad", "surf", "arc", "text", "total"], "options": ["select"], "description": "部件数量统计", "description_en": "Feature count statistics"},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "Symbol 属性", "description_en": "Symbol attributes"},
            {"name": "FEATURES", "params": [], "options": ["break_sr", "select", "break_feat"], "description": "部件原始 FEATURES 明细", "description_en": "Raw FEATURES detail of features", "kind": "text"},
        ],
    },
    {
        "name": "eda",
        "description": "设计信息 EDA（元件）", "description_en": "Design information EDA (components)",
        "path": "$JOB/<step>",
        "example": "-t eda -e <job>/<step>",
        "categories": [
            {"name": "NCOMPS", "params": [], "options": ["top", "bottom"], "description": "元件数量；top/bottom 指定板面", "description_en": "Component count; top/bottom selects the board side"},
            {"name": "TH", "params": [], "options": ["select", "top", "bottom"], "description": "元件厚度限制", "description_en": "Component thickness limits"},
            {"name": "COMP", "params": ["part", "refdes", "package", "centroidx", "centroidy", "npins", "pin0x", "pin0y", "side", "rotation", "mirror", "color", "serial", "limitminx", "limitmaxx", "limitminy", "limitmaxy"], "options": ["select", "top", "bottom"], "description": "元件详细信息（分组输出）", "description_en": "Detailed component information (grouped output)"},
            {"name": "PART", "params": [], "options": [], "description": "元件料号", "description_en": "Component part number"},
            {"name": "REFDES", "params": [], "options": [], "description": "元件位号", "description_en": "Component reference designator"},
            {"name": "PACKAGE", "params": [], "options": [], "description": "封装", "description_en": "Package"},
            {"name": "X", "params": [], "options": [], "description": "X 坐标", "description_en": "X coordinate"},
            {"name": "Y", "params": [], "options": [], "description": "Y 坐标", "description_en": "Y coordinate"},
            {"name": "NPINS", "params": [], "options": [], "description": "引脚数", "description_en": "Pin count"},
            {"name": "SIDE", "params": [], "options": [], "description": "所在板面", "description_en": "Board side"},
            {"name": "ROTATION", "params": [], "options": [], "description": "旋转角度", "description_en": "Rotation angle"},
            {"name": "MIRROR", "params": [], "options": [], "description": "是否镜像", "description_en": "Whether mirrored"},
            {"name": "COLOR", "params": [], "options": [], "description": "颜色", "description_en": "Color"},
            {"name": "SERIAL", "params": [], "options": [], "description": "序号", "description_en": "Serial number"},
            {"name": "PIN0X", "params": [], "options": [], "description": "1 号引脚 X", "description_en": "Pin 1 X"},
            {"name": "PIN0Y", "params": [], "options": [], "description": "1 号引脚 Y", "description_en": "Pin 1 Y"},
            {"name": "LIMITMINX", "params": [], "options": [], "description": "元件 X 最小限制", "description_en": "Component minimum X limit"},
            {"name": "LIMITMAXX", "params": [], "options": [], "description": "元件 X 最大限制", "description_en": "Component maximum X limit"},
            {"name": "LIMITMINY", "params": [], "options": [], "description": "元件 Y 最小限制", "description_en": "Component minimum Y limit"},
            {"name": "LIMITMAXY", "params": [], "options": [], "description": "元件 Y 最大限制", "description_en": "Component maximum Y limit"},
        ],
    },
    {
        "name": "comp",
        "description": "元件层 Comp", "description_en": "Component layer Comp",
        "path": "$JOB/<step>/<layer>/<num>",
        "example": "-t comp -e <job>/<step>/<layer>/<num>",
        "categories": [
            {"name": "PIN", "params": ["num", "x", "y"], "options": [], "description": "引脚编号与坐标", "description_en": "Pin number and coordinates"},
            {"name": "ATTRIBUTE", "params": ["name", "val"], "options": [], "description": "元件属性", "description_en": "Component attributes"},
            {"name": "PROPERTIES", "params": ["name", "val"], "options": [], "description": "元件属性（Properties）", "description_en": "Component properties"},
        ],
    },
    {
        "name": "layer",
        "description": "层 Layer", "description_en": "Layer",
        "path": "$JOB/<step>/<layer>",
        "example": "-t layer -e <job>/<step>/<layer>",
        "categories": [
            {"name": "CONTEXT", "params": [], "options": [], "description": "层上下文：board / misc", "description_en": "Layer context: board / misc"},
            {"name": "TYPE", "params": [], "options": [], "description": "层类型：signal / power_ground / drill / solder_mask / silk_screen 等", "description_en": "Layer type: signal / power_ground / drill / solder_mask / silk_screen, etc."},
            {"name": "POLARITY", "params": [], "options": [], "description": "层极性：positive / negative", "description_en": "Layer polarity: positive / negative"},
            {"name": "SIDE", "params": [], "options": [], "description": "所在板面：top / bottom / inner / none", "description_en": "Board side: top / bottom / inner / none"},
            {"name": "DRL_START", "params": [], "options": [], "description": "钻孔起始层", "description_en": "Drill start layer"},
            {"name": "DRL_END", "params": [], "options": [], "description": "钻孔结束层", "description_en": "Drill end layer"},
            {"name": "FOIL_SIDE", "params": [], "options": [], "description": "按芯板计算所在面（不含 comp / sold）", "description_en": "Side computed from the core (excluding comp / sold)"},
            {"name": "SHEET_SIDE", "params": [], "options": [], "description": "含 comp / sold 后的所在面", "description_en": "Side after including comp / sold"},
            {"name": "ROW", "params": [], "options": [], "description": "层在 Matrix 中的行号", "description_en": "Row number of the layer in the Matrix"},
            {"name": "LIMITS", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "层内容坐标范围", "description_en": "Coordinate extents of the layer content"},
            {"name": "SLOT_HIST", "params": [], "options": [], "description": "槽孔统计", "description_en": "Slot count statistics"},
            {"name": "SYMS_HIST", "params": ["symbol", "line", "pad", "arc"], "options": ["break_sr"], "description": "层内各 Symbol 的部件数量", "description_en": "Feature count for each Symbol in the layer"},
            {"name": "FEAT_HIST", "params": ["line", "pad", "arc", "text", "surf", "total"], "options": ["select", "break_sr"], "description": "层内部件数量统计", "description_en": "Feature count statistics within the layer"},
            {"name": "NUM_TOOL", "params": [], "options": [], "description": "刀具数量", "description_en": "Tool count"},
            {"name": "TOOL", "params": ["num", "count", "shape", "type", "type2", "min_tol", "max_tol", "finish_size", "drill_size", "bit", "slot_len"], "options": [], "description": "钻孔/刀具信息：编号、数量、形状、镀通属性、公差、成品/钻孔尺寸、钻嘴、槽长", "description_en": "Drill/tool information: number, count, shape, plated-through attribute, tolerance, finished/drill size, drill bit, slot length"},
            {"name": "TOOL_SLOTS", "params": [], "options": [], "description": "钻孔管理器中的槽孔设计信息", "description_en": "Slot design information in the drill manager"},
            {"name": "TOOL_THICK", "params": [], "options": [], "description": "钻孔管理器中的板厚信息", "description_en": "Board thickness information in the drill manager"},
            {"name": "TOOL_USER", "params": [], "options": [], "description": "钻孔管理器的用户参数", "description_en": "User parameters of the drill manager"},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "层属性（.comment、.copper_thickness、.layer_class 等）", "description_en": "Layer attributes (.comment, .copper_thickness, .layer_class, etc.)"},
            {"name": "FEATURES", "params": [], "options": ["break_sr", "break_feat", "select"], "description": "层内所有部件原始记录", "description_en": "Raw records of all features in the layer", "kind": "text"},
            {"name": "NCSETS_LIST", "params": [], "options": [], "description": "钻孔输出（ncset）列表", "description_en": "Drill output (ncset) list"},
            {"name": "AOISETS_LIST", "params": [], "options": [], "description": "AOI（aoiset）列表", "description_en": "AOI (aoiset) list"},
            {"name": "NCRSETS_LIST", "params": [], "options": [], "description": "铣输出（ncrset）列表", "description_en": "Rout output (ncrset) list"},
            {"name": "IS_CHANGED", "params": [], "options": [], "description": "层是否有未保存修改", "description_en": "Whether the layer has unsaved changes"},
            {"name": "LPD", "params": ["was_input", "is_defined", "polarity", "speed", "xstretch", "ystretch", "xshift", "yshift", "xmirror", "ymirror", "copper_area", "xcenter", "ycenter", "xcenter_inch", "ycenter_inch", "plot_kind1", "plot_kind2", "minvec", "advec", "minflash", "adflash", "conductors1", "conductors2", "conductors3", "conductors4", "conductors5", "media", "resolution", "smoothing", "swap_axes", "def_ext_lpd", "res_value", "res_units", "enl_pol", "enl_other", "enl_panel", "overlap", "enl_img_sym", "enl_0_vecs", "enl_sym", "enl_sym_by", "sym_name1", "enl_by1", "sym_name2", "enl_by2", "sym_name3", "enl_by3", "sym_name4", "enl_by4", "sym_name5", "enl_by5", "sym_name6", "enl_by6", "sym_name7", "enl_by7", "sym_name8", "enl_by8", "sym_name9", "enl_by9", "sym_name10", "enl_by10", "enl_ctr_by", "device_type", "quality"], "options": [], "description": "输出 Gerber（LPD）参数", "description_en": "Gerber output (LPD) parameters"},
            {"name": "LPM", "params": [], "options": [], "description": "输出光绘（LPM）参数，参数与 LPD 相同", "description_en": "Photoplot output (LPM) parameters; same parameters as LPD"},
        ],
    },
    {
        "name": "stackup",
        "description": "叠板 Stackup", "description_en": "Stackup",
        "path": "$JOB/<stackup>",
        "example": "-t stackup -e <job>/<stackup>",
        "categories": [
            {"name": "WIDTH", "params": [], "options": [], "description": "叠板宽度", "description_en": "Stackup width"},
            {"name": "HEIGHT", "params": [], "options": [], "description": "叠板高度", "description_en": "Stackup height"},
            {"name": "TARGET_THICK", "params": [], "options": [], "description": "目标总厚", "description_en": "Target total thickness"},
            {"name": "TARGET_POS_TOL", "params": [], "options": [], "description": "厚度正公差", "description_en": "Positive thickness tolerance"},
            {"name": "TARGET_NEG_TOL", "params": [], "options": [], "description": "厚度负公差", "description_en": "Negative thickness tolerance"},
            {"name": "VENDOR", "params": [], "options": [], "description": "供应商", "description_en": "Vendor"},
            {"name": "COST", "params": [], "options": [], "description": "成本", "description_en": "Cost"},
            {"name": "THICK", "params": [], "options": [], "description": "总厚度", "description_en": "Total thickness"},
            {"name": "LAM_THICK", "params": [], "options": [], "description": "压合厚度", "description_en": "Lamination thickness"},
            {"name": "MASK_LAM_THICK", "params": [], "options": [], "description": "阻焊压合厚度", "description_en": "Solder mask lamination thickness"},
            {"name": "PLATED_THICK", "params": [], "options": [], "description": "镀层厚度", "description_en": "Plated thickness"},
            {"name": "MASKPLATE_THICK", "params": [], "options": [], "description": "阻焊镀层厚度", "description_en": "Solder mask plating thickness"},
            {"name": "IS_MIRROR", "params": [], "options": [], "description": "是否镜像", "description_en": "Whether mirrored"},
            {"name": "CONSTRUCT", "params": [], "options": [], "description": "叠板构造", "description_en": "Stackup construction"},
            {"name": "PLATE_THICK", "params": [], "options": [], "description": "板厚", "description_en": "Board thickness"},
            {"name": "MASK_THICK", "params": [], "options": [], "description": "阻焊厚度", "description_en": "Solder mask thickness"},
            {"name": "THICK_TYPE", "params": [], "options": [], "description": "厚度类型", "description_en": "Thickness type"},
            {"name": "PILE", "params": ["cost", "material", "weave", "thick", "pos_tol", "neg_tol", "name", "cat_num", "vendor", "upsidedown"], "options": [], "description": "叠板料层明细", "description_en": "Stackup material-layer detail"},
            {"name": "PRESSED", "params": ["material", "thick", "known", "side"], "options": [], "description": "压合层信息", "description_en": "Pressed layer information"},
            {"name": "LAYER", "params": ["serial", "name", "oz"], "options": [], "description": "叠板中的层：序号、名称、铜厚（oz）", "description_en": "Layers in the stackup: serial, name, copper thickness (oz)"},
            {"name": "VALID", "params": [], "options": [], "description": "叠板是否有效", "description_en": "Whether the stackup is valid"},
            {"name": "IMP", "params": ["model", "ref1", "ref2", "lyr", "dual_lyr", "imp", "imp_pos_tol", "imp_neg_tol", "target", "target_tol", "orig_width", "curr_width", "orig_space", "curr_space", "width_plus", "width_minus"], "options": [], "description": "阻抗模型参数", "description_en": "Impedance model parameters"},
            {"name": "ALLOW_CHANGE", "params": [], "options": [], "description": "是否允许更改", "description_en": "Whether changes are allowed"},
            {"name": "WIDTH_VAR", "params": [], "options": [], "description": "线宽变化量", "description_en": "Line width variation"},
            {"name": "ETCH_FACTOR", "params": [], "options": [], "description": "蚀刻因子", "description_en": "Etch factor"},
            {"name": "MASK_ER", "params": [], "options": [], "description": "阻焊介电常数", "description_en": "Solder mask dielectric constant"},
            {"name": "FREQ", "params": [], "options": [], "description": "频率", "description_en": "Frequency"},
            {"name": "RESIN_ER", "params": [], "options": [], "description": "树脂介电常数", "description_en": "Resin dielectric constant"},
            {"name": "COPPER_LOSS", "params": [], "options": [], "description": "铜损", "description_en": "Copper loss"},
            {"name": "VIA_PLATE_THICK", "params": [], "options": [], "description": "过孔镀层厚度", "description_en": "Via plating thickness"},
            {"name": "SEQ_LAM", "params": ["layer", "num"], "options": [], "description": "顺序压合", "description_en": "Sequential lamination"},
        ],
    },
    {
        "name": "wheel",
        "description": "Wheel 文件", "description_en": "Wheel file",
        "path": "$JOB/<wheel>",
        "example": "-t wheel -e <job>/<wheel>",
        "categories": [
            {"name": "DCODE", "params": ["symbol", "angle", "mirror"], "options": [], "description": "各 D 码参数", "description_en": "Parameters of each D-code"},
        ],
    },
    {
        "name": "matrix",
        "description": "Matrix 矩阵", "description_en": "Matrix",
        "path": "$JOB/matrix",
        "example": "-t matrix -e <job>/matrix",
        "categories": [
            {"name": "NUM_ROWS", "params": [], "options": [], "description": "行数", "description_en": "Number of rows"},
            {"name": "NUM_COLS", "params": [], "options": [], "description": "列数（Step 组数量）", "description_en": "Number of columns (number of Step groups)"},
            {"name": "NUM_LAYERS", "params": [], "options": [], "description": "非空层数", "description_en": "Number of non-empty layers"},
            {"name": "NUM_STEPS", "params": [], "options": [], "description": "非空 Step 数", "description_en": "Number of non-empty Steps"},
            {"name": "ROW", "params": ["row", "type", "name", "context", "layer_type", "polarity", "side", "drl_start", "drl_end", "foil_side", "sheet_side"], "options": [], "description": "层详细信息（逐行）", "description_en": "Detailed layer information (row by row)"},
            {"name": "COL", "params": ["col", "type", "step_name"], "options": [], "description": "组详细信息（逐列）", "description_en": "Detailed group information (column by column)"},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "Matrix 属性", "description_en": "Matrix attributes"},
        ],
    },
    {
        "name": "check",
        "description": "分析报告 Check", "description_en": "Analysis report Check",
        "path": "$JOB/<step>/<check>",
        "example": "-t check -e <job>/<step>/<check> -o action=<n>",
        "categories": [
            {"name": "CHK_ATTR", "params": ["name", "val", "exists"], "options": ["action"], "description": "Check 属性列表（name/val/exists 三列）", "description_en": "Check attribute list (three columns: name/val/exists)", "kind": "text"},
            {"name": "LAST_TIME", "params": [], "options": ["action"], "description": "最后运行时间", "description_en": "Last run time"},
            {"name": "DURATION", "params": [], "options": ["action"], "description": "运行耗时（gDURATION）", "description_en": "Run duration (gDURATION)"},
            {"name": "NUM_ACT", "params": [], "options": ["action"], "description": "分析项目总数", "description_en": "Total number of analysis items"},
            {"name": "TITLE", "params": [], "options": ["action"], "description": "Check 标题", "description_en": "Check title"},
            {"name": "STATUS", "params": [], "options": ["action"], "description": "是否已运行", "description_en": "Whether it has been run"},
            {"name": "ERF", "params": [], "options": ["action"], "description": "ERF 参数内容", "description_en": "ERF parameter content", "kind": "text"},
            {"name": "MEAS", "params": [], "options": ["action", "category", "severity", "index"], "description": "详细测量/问题报告", "description_en": "Detailed measurement/problem report", "kind": "text"},
            {"name": "REPORT", "params": [], "options": ["action", "category"], "description": "按类别与范围分类统计的报告", "description_en": "Report summarized by category and scope", "kind": "text"},
            {"name": "MEAS_DISP_ID", "params": [], "options": ["action", "category", "layer"], "description": "报告问题点对应的层", "description_en": "Layer corresponding to each reported problem point", "kind": "text"},
            {"name": "FORCE_LIB", "params": [], "options": [], "description": "用户属性/强制库信息", "description_en": "User attribute/force-library information", "kind": "text"},
        ],
    },
    {
        "name": "attributes",
        "description": "属性 Attributes", "description_en": "Attributes",
        "path": "$JOB",
        "example": "-t attributes -e <job>",
        "categories": [
            {"name": "NUM_ATR", "params": [], "options": ["deleted"], "description": "属性总数", "description_en": "Total number of attributes"},
            {"name": "ATR", "params": ["name", "changed", "context", "type", "entity", "def", "min_txt_len", "max_txt_len", "options", "options_del", "min_int_val", "max_int_val", "min_flt_val", "max_flt_val"], "options": ["deleted"], "description": "属性定义明细", "description_en": "Attribute definition detail"},
        ],
    },
    {
        "name": "panel_classes",
        "description": "拼版精灵 Panel Class", "description_en": "Panelization wizard Panel Class",
        "path": "$JOB",
        "example": "-t panel_classes -e <job>",
        "categories": [
            {"name": "NUM_CLS", "params": [], "options": [], "description": "面板类别数量", "description_en": "Number of panel classes"},
            {"name": "CLS", "params": ["name", "width", "height", "t_active", "b_active", "l_active", "r_active", "sr_margin", "sr_orient"], "options": [], "description": "面板类别尺寸、四边有效范围、拼版间距与方向", "description_en": "Panel class size, active extent on each of the four sides, step-and-repeat margin and orientation"},
        ],
    },
    {
        "name": "netlist",
        "description": "网络对比 Netlist", "description_en": "Netlist comparison",
        "path": "$JOB/<step>/<netlist>",
        "example": "-t netlist -e <job>/<step>/<netlist>",
        "categories": [
            {"name": "NUM_NETS", "params": [], "options": [], "description": "网络数量", "description_en": "Number of nets"},
            {"name": "END_PT_TOP", "params": [], "options": [], "description": "Top 端点", "description_en": "Top endpoints"},
            {"name": "END_PT_BOT", "params": [], "options": [], "description": "Bottom 端点", "description_en": "Bottom endpoints"},
            {"name": "END_PT_TH", "params": [], "options": [], "description": "通孔端点", "description_en": "Through-hole endpoints"},
            {"name": "NET_PT_TOP", "params": [], "options": [], "description": "Top 网络点", "description_en": "Top net points"},
            {"name": "NET_PT_BOT", "params": [], "options": [], "description": "Bottom 网络点", "description_en": "Bottom net points"},
            {"name": "NET_PT_TH", "params": [], "options": [], "description": "通孔网络点", "description_en": "Through-hole net points"},
            {"name": "MACHINE", "params": [], "options": [], "description": "测试机台", "description_en": "Test machine"},
            {"name": "NUM_SPLITS", "params": [], "options": [], "description": "分割数", "description_en": "Number of splits"},
            {"name": "NUM_STAGES", "params": [], "options": [], "description": "阶段数", "description_en": "Number of stages"},
        ],
    },
    {
        "name": "ncset",
        "description": "钻孔输出 NC Set", "description_en": "Drill output NC Set",
        "path": "$JOB/<step>/<layer>/<ncset>",
        "example": "-t ncset -e <job>/<step>/<layer>/<ncset>",
        "categories": [
            {"name": "REG", "params": ["xoff", "yoff", "mirror", "angle", "xscale", "yscale", "scale_x_orig", "scale_y_orig", "xorigin", "yorigin", "version"], "options": [], "description": "涨缩/偏移/镜像设置", "description_en": "Scale/offset/mirror settings"},
            {"name": "FORMAT", "params": ["name", "zeroes", "units", "tool_unit", "nf1", "nf2", "decimal", "incr", "rep"], "options": [], "description": "输出格式：Excellon 版本、补零、单位、整数/小数位等", "description_en": "Output format: Excellon version, zero suppression, units, integer/decimal digits, etc."},
            {"name": "MACHINE", "params": [], "options": [], "description": "机台信息", "description_en": "Machine information"},
        ],
    },
    {
        "name": "ncrset",
        "description": "铣输出 NCR Set", "description_en": "Rout output NCR Set",
        "path": "$JOB/<step>/<layer>/<ncrset>",
        "example": "-t ncrset -e <job>/<step>/<layer>/<ncrset>",
        "categories": [
            {"name": "MACHINE", "params": [], "options": [], "description": "铣机台信息", "description_en": "Rout machine information"},
            {"name": "REG", "params": ["xoff", "yoff", "mirror", "angle", "xscale", "yscale", "scale_x_orig", "scale_y_orig", "xorigin", "yorigin", "version"], "options": [], "description": "涨缩/偏移设置", "description_en": "Scale/offset settings"},
            {"name": "FORMAT", "params": ["name", "zeroes", "units", "tool_unit", "nf1", "nf2", "decimal"], "options": [], "description": "铣输出格式", "description_en": "Rout output format"},
        ],
    },
    {
        "name": "etset",
        "description": "测试点 ET Set", "description_en": "Test point ET Set",
        "path": "$JOB/<step>/<etset>",
        "example": "-t etset -e <job>/<step>/<etset>",
        "categories": [
            {"name": "SPLITS_LIST", "params": [], "options": [], "description": "分割列表", "description_en": "Split list"},
            {"name": "ADAPTER_NAME", "params": ["split"], "options": [], "description": "测试架名称", "description_en": "Test adapter name"},
            {"name": "ADAPTER_LIM", "params": ["xmin", "ymin", "xmax", "ymax"], "options": ["split", "side"], "description": "测试架范围", "description_en": "Test adapter extents"},
            {"name": "GRID_LIM", "params": ["xmin", "ymin", "xmax", "ymax"], "options": ["split", "side"], "description": "网格范围", "description_en": "Grid extents"},
            {"name": "TESTER_TYPE", "params": ["split"], "options": [], "description": "测试机类型", "description_en": "Tester type"},
        ],
    },
    {
        "name": "notes",
        "description": "注记 Notes", "description_en": "Notes",
        "path": "$JOB/<step>/<layer>/notes",
        "example": "-t notes -e <job>/<step>/<layer>/notes",
        "categories": [
            {"name": "NOTE", "params": ["date", "time", "user", "x", "y", "text"], "options": [], "description": "注记：日期、时间、用户、坐标、文字", "description_en": "Note: date, time, user, coordinates, text"},
        ],
    },
    {
        "name": "camtek-aoiset",
        "description": "Camtek AOI 设置", "description_en": "Camtek AOI settings",
        "path": "$JOB/<step>/<layer>/<aoiset>",
        "example": "-t camtek-aoiset -e <job>/<step>/<layer>/<aoiset>",
        "categories": [
            {"name": "NUM_X_FRAMES", "params": [], "options": [], "description": "X 方向 Frame 数", "description_en": "Number of frames in X"},
            {"name": "NUM_Y_FRAMES", "params": [], "options": [], "description": "Y 方向 Frame 数", "description_en": "Number of frames in Y"},
            {"name": "SCAN_AREA", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "扫描区域", "description_en": "Scan area"},
            {"name": "ANGLE", "params": [], "options": [], "description": "角度", "description_en": "Angle"},
            {"name": "MIRROR", "params": [], "options": [], "description": "是否镜像", "description_en": "Whether mirrored"},
        ],
    },
    {
        "name": "mania_aoiset",
        "description": "Mania AOI 设置", "description_en": "Mania AOI settings",
        "path": "$JOB/<step>/<layer>/<aoiset>",
        "example": "-t mania_aoiset -e <job>/<step>/<layer>/<aoiset>",
        "categories": [
            {"name": "X_OFFSET", "params": [], "options": [], "description": "X 偏移", "description_en": "X offset"},
            {"name": "Y_OFFSET", "params": [], "options": [], "description": "Y 偏移", "description_en": "Y offset"},
            {"name": "RESOLUTION", "params": [], "options": [], "description": "分辨率", "description_en": "Resolution"},
        ],
    },
]


def iter_categories():
    for entity in ENTITIES:
        for category in entity["categories"]:
            yield entity, category
