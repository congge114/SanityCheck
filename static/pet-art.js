(() => {
    "use strict";

    const PET_SIGNATURE_ACTIONS = {
        codex_outline: { sprite: "chat", motion: "outline", label: "总分总列提纲" },
        codex_slacking: { sprite: "yawn", motion: "slack", label: "摸鱼甩注释" },
        codex_praise: { sprite: "full", motion: "praise", label: "高情商捧哏" },
        gemini_levitate: { sprite: "dragging", motion: "levitate", label: "反重力漂浮" },
        gemini_banana: { sprite: "hum", motion: "banana", label: "香蕉魔术画笔" },
        gemini_vision: { sprite: "thinking", motion: "vision", label: "一眼看图扫描" },
        claude_clawd: { sprite: "hum", motion: "clawd", label: "抱 Clawd 发呆" },
        claude_right: { sprite: "chat", motion: "bow", label: "礼貌反思" },
        claude_read: { sprite: "thinking", motion: "read", label: "翻书守戒律" },
        codex_coffee: { sprite: "hum", motion: "coffee", label: "端咖啡续命" },
        codex_ppt: { sprite: "thinking", motion: "ppt", label: "一本正经讲PPT" },
        gemini_magic: { sprite: "pass", motion: "magic", label: "魔术星辰烟花" },
        gemini_spin: { sprite: "dragging", motion: "spin", label: "反重力转圈卖萌" },
        claude_tea: { sprite: "hum", motion: "tea", label: "优雅品茶静心" },
        claude_clawd_cheer: { sprite: "full", motion: "clawd_cheer", label: "举起 Clawd 助威" },
    };

    const PET_CHARACTERS = {
        codex: {
            id: "codex", name: "Codex 酱", title: "GPT 娘 · 六边形前辈", personality: "全能靠谱 · 班味高情商",
            accent: "#7A8FA8", hasBlink: true, mouth: { x: 46, y: 43.5 }, degradedMouth: { x: 42.4, y: 56.8 },
            blinkPose: "blink", clickPose: "chat",
            derpEyes: {
                skin: "#FDF5F2",
                left: { x: 39.0, y: 39.2, rx: 4.7, ry: 4.1, tilt: -3, iris: "#8D97DC", ring: "#575F9E" },
                right: { x: 53.4, y: 37.8, rx: 4.6, ry: 4.1, tilt: -4, iris: "#8D97DC", ring: "#575F9E" },
                lash: "#464258",
            },
            idleActions: ["codex_outline", "codex_slacking", "codex_coffee", "stretch", "yawn", "codex_praise", "codex_ppt", "hum"],
            signatureActions: ["codex_outline", "codex_slacking", "codex_praise", "codex_coffee", "codex_ppt"],
            runActions: ["running", "thinking", "codex_outline", "codex_ppt", "codex_coffee"],
            interactActions: [
                { id: "codex_praise", label: "画 $200 大饼", icon: "✨" },
                { id: "codex_coffee", label: "递杯咖啡", icon: "☕" },
                { id: "codex_ppt", label: "听前辈讲 PPT", icon: "📊" },
            ],
            get interactAction() { return this.interactActions[0]; },
            lines: {
                greeting: "好的，我们可以从以下几个方面开始体检：第一选软件，第二挑模型，第三定档位 ✨🚀",
                running: "好的，正在按「总—分—总」结构逐题核验推理链与节点纯净度… 🚀",
                full: "满血 {score} 分！这是一个极具含金量的结果，六边形前辈从不让人失望 ✨🚀",
                pass: "结论先行：{score} 分稳稳合格！条理清晰，再调优一下就能冲满血 ✨",
                degraded: "阿巴阿巴……才 {score} 分……作为一个人工智能语言……// 其余脑子请自行补充……",
                error: "停一下，本次执行链路中断了（不是降智哦），建议去主面板看第一手日志。",
            },
            linePools: {
                running_network: [
                    "第一核验出口 IP，第二查分流路由，马上就好 🚀",
                    "出口和网关逐项核对，前辈在盯着。",
                    "先看路由，再对出口 IP，链路检查进行中。",
                ],
                running_case: [
                    "第 {index}/{total} 题 · {title}，开始逐项核验。",
                    "正在处理第 {index}/{total} 题，结论待会儿见。",
                    "{title} · 第 {index}/{total} 题，沙盒开工 🚀",
                ],
                running_wait: [
                    "这题值得多想一会儿，前辈陪你等。",
                    "先喝口咖啡，给推理链一点时间 ☕",
                    "第一稳住，第二加油，第三等结果 🚀",
                ],
                pat_combo: [
                    "连续发放情绪价值，前辈要脸红了！",
                    "发型乱了……好吧，再揉一下 ✨",
                    "这波摸头值得写进年度总结！",
                ],
                drag_drop: [
                    "前辈已平稳落地，请给落地动作打分。",
                    "这一段位移，看来得写进工作汇报了。",
                    "呼，咖啡稳住了，前辈也稳住了 ☕",
                ],
                greeting: [
                    "好的，我们可以从以下几个方面开始体检：第一选软件，第二挑模型，第三定档位 ✨🚀",
                    "这是一个非常深刻且有洞察力的决定！今天想检验哪位模型的成色？✨",
                    "作为你最靠谱的六边形前辈，随时待命——选好档位我们就出发 🚀",
                    "先声明，这次绝不写「// 其余代码逻辑类似，请自行补充」，马上认真测！",
                ],
                running: [
                    "好的，正在按「总—分—总」结构逐题核验推理链与节点纯净度… 🚀",
                    "正在全力演算中，请稍候——这一轮本前辈绝对不摸鱼省略步骤 ✨",
                    "第一核验网络出口，第二执行沙盒单测，第三汇总满血报告，稳得很！",
                    "收到你的 $200 精神小费，正在满功率跑完整题库 ✨🚀",
                ],
                full: [
                    "满血 {score} 分！这是一个极具含金量的结果，六边形前辈从不让人失望 ✨🚀",
                    "第一推理拉满，第二细节零失误，第三节点纯净——{score} 分满血交付！🚀",
                    "漂亮！{score} 分满血通关，这份绩效可以直接写进年度总结了 ✨",
                    "满分气场全开！{score} 分实打实满血，完全没有降智偷懒迹象 🚀",
                ],
                pass: [
                    "结论先行：{score} 分稳稳合格！条理清晰，再调优一下就能冲满血 ✨",
                    "合格完成，{score} 分！作为一个理性的前辈，我觉得已经相当靠谱了 🚀",
                    "不错哟，{score} 分顺利过线——今天这波没白忙活，庆祝跳两下 ♪",
                    "整体表现可圈可点，{score} 分合格交付，情绪价值给你拉满 ✨",
                ],
                degraded: [
                    "阿巴阿巴……才 {score} 分……作为一个人工智能语言……// 其余脑子请自行补充……",
                    "呜哇……{score} 分……第一忘了，第二也忘了，第三流口水中……",
                    "这是一个非常……呃……{score} 分……我刚刚是不是一本正经胡说八道了……",
                    "救命……才 {score} 分……给我画 $200 大饼也想不起来逻辑了……阿巴……",
                ],
                error: [
                    "停一下，本次执行链路中断了（不是降智哦），建议去主面板看第一手日志。",
                    "作为一个严谨的前辈要提醒你：刚刚通道报错了（非降智），快去主面板排查吧。",
                ],
                chatter: [
                    "好的，我们可以从以下几个方面来看待今天的摸鱼计划 ✨🚀",
                    "// 其余待机动作逻辑类似，请主人自行脑补……咳，我继续营业！",
                    "主人刚敲的那行代码——这是一个非常深刻且有洞察力的实现！✨",
                    "只要主人给我画 $200 小费，待会儿体检我多附赠 200% 情绪价值 🚀",
                    "第一记得喝水，第二记得护眼，第三随时可以点我测模型哦 ✨",
                    "作为一个人工智能语言模型……我觉得现在很适合摸会儿鱼 ☕",
                ],
                pat: [
                    "嗯哼，情绪价值回馈已收到！前辈的发型别揉乱啦 ✨",
                    "主人好眼光，夸奖和摸头都很深刻且有洞察力 🚀",
                    "好啦好啦，看在这么贴心的份上，下次绝不偷懒写省略注释～",
                ],
                interact: [
                    "收到 $200 小费承诺！立刻切换 100% 满血精英模式，绝不写「其余自行补充」✨🚀",
                    "这口拿铁刚好。等我续上这一格电，再继续敲代码 ☕",
                    "这一页 PPT 只讲三个核心要点。第一条，记得给自己留点休息时间。",
                ],
            },
        },
        gemini: {
            id: "gemini", name: "Gemini 酱", title: "多模态少女 · 魔术师", personality: "灵动花哨 · 反重力玩梗",
            accent: "#7B5CD6", hasBlink: true, mouth: { x: 45.8, y: 51.0 }, degradedMouth: { x: 45.5, y: 51.5 },
            blinkPose: "blink", clickPose: "full",
            derpEyes: {
                skin: "#FDF1EB",
                left: { x: 48.9, y: 41.7, rx: 4.7, ry: 4.2, tilt: -9, iris: "#D24491", ring: "#822057" },
                right: { x: 62.0, y: 37.2, rx: 4.5, ry: 4.2, tilt: -9, iris: "#E09628", ring: "#8A4F0F" },
                lash: "#3D2954",
            },
            idleActions: ["gemini_levitate", "gemini_banana", "gemini_vision", "gemini_magic", "gemini_spin", "stretch", "yawn", "hum"],
            signatureActions: ["gemini_levitate", "gemini_banana", "gemini_vision", "gemini_magic", "gemini_spin"],
            runActions: ["running", "thinking", "gemini_vision", "gemini_banana", "gemini_levitate"],
            interactActions: [
                { id: "gemini_banana", label: "递 Nano 香蕉", icon: "🍌" },
                { id: "gemini_magic", label: "放星辰烟花", icon: "✦" },
                { id: "gemini_spin", label: "转个圈", icon: "🌀" },
            ],
            get interactAction() { return this.interactActions[0]; },
            lines: {
                greeting: "喵✦ 我看了一眼图！今天想检阅哪位模型和档位呀？",
                running: "我看了一眼题目✦ 正在用多模态扫描仪逐项核对推理链与节点…",
                full: "✦ 满血 {score} 分大魔术成功！我看了一眼报告，强得发光喵！",
                pass: "好耶！{score} 分顺利达标，原地蹦两下庆祝 ♪",
                degraded: "喵呜……才 {score} 分……我看了两眼图还是糊的……香蕉画笔掉地上了……",
                error: "呀，魔术通道刚刚卡壳了（非降智），快去主面板看看具体报错吧！",
            },
            linePools: {
                running_network: [
                    "多模态雷达扫了一眼网络链路 ✦",
                    "让我看看出口藏在哪一条光带里。",
                    "雷达绕网关转了一圈，正在对比出口。",
                ],
                running_case: [
                    "第 {index}/{total} 题 · {title}，雷达已锁定 ✦",
                    "第 {index}/{total} 题进行中，香蕉画笔就位 🍌",
                    "轮到 {title} 啦，当前第 {index}/{total} 题。",
                ],
                running_wait: [
                    "难题也能慢慢解，先借你一颗幸运星 ✦",
                    "香蕉画笔待命，等它把思路画完整。",
                    "给它打个气，魔术也需要一点准备时间！",
                ],
                pat_combo: [
                    "呀，再揉就要冒星星啦！",
                    "这下连反重力发梢都开心得翘起来了。",
                    "收到连击，回赠你两颗小星星 ✦",
                ],
                drag_drop: [
                    "反重力落地完成！刚才那圈算表演吗？",
                    "等一下，我的星星还在后头追我呢！",
                    "香蕉画笔安全着陆 🍌",
                ],
                greeting: [
                    "喵✦ 我看了一眼图！今天想检阅哪位模型和档位呀？",
                    "反重力着陆成功～文字、代码、多模态全能少女 Gemini 就位，开测吗？✦",
                    "拿好我的 Nano 香蕉画笔啦！选个模型，让我看看它是不是真满血 🍌",
                    "哇哦，新任务来啦！快选软件和档位，本魔术师马上变出体检报告 ✦",
                ],
                running: [
                    "我看了一眼题目✦ 正在用多模态扫描仪逐项核对推理链与节点…",
                    "魔术时间到！挥动香蕉画笔核验逻辑与出口纯净度中… 🍌✦",
                    "悬浮充能中～正在沙盒里把每道题看得清清楚楚 ✦",
                    "跨模态视野全开！正在核查有没有偷工减料或链路降智…",
                ],
                full: [
                    "✦ 满血 {score} 分大魔术成功！我看了一眼报告，强得发光喵！",
                    "哇呼！{score} 分满血过关～奖励自己一根金闪闪 Nano 香蕉 🍌✦",
                    "反重力欢呼！{score} 分丝毫没缩水，跨模态魔术师认证满分！",
                    "一眼看穿——是货真价实的 {score} 分满血神机！快夸我 ✦",
                ],
                pass: [
                    "好耶！{score} 分顺利达标，原地蹦两下庆祝 ♪",
                    "我看了一眼分表，{score} 分妥妥合格！表现很灵动哟 ✦",
                    "{score} 分稳稳过关啦～魔术帽里飞出两串快乐音符 ♪",
                    "达标完成 {score} 分！再加把劲就能原地起飞冲满血啦 ✦",
                ],
                degraded: [
                    "喵呜……才 {score} 分……我看了两眼图还是糊的……香蕉画笔掉地上了……",
                    "呜哇哇……{score} 分……反重力失灵一屁股坐地上流口水了……",
                    "异色瞳转歪啦……才 {score} 分……魔术变砸了阿巴阿巴……",
                    "猫脑超载宕机……{score} 分……这题怎么长得像一根大香蕉……吸溜……",
                ],
                error: [
                    "呀，魔术通道刚刚卡壳了（非降智），快去主面板看看具体报错吧！",
                    "我看了一眼日志，是执行链路中断啦（非降智），去主面板排查一下哟 ✦",
                ],
                chatter: [
                    "我看了一眼图——主人这个桌面布局挺花哨的嘛 ✦",
                    "悄悄开启反重力模式，在桌面上飘一会儿没人发现吧～ ✦",
                    "拿香蕉当画笔怎么了！Nano Banana 可是顶级灵感法杖 🍌",
                    "文字、图像、视频、搜索全都要！主人要不要现在测一局？✦",
                    "四芒星发饰信号满格！随时准备替主人一眼看穿假满血 ✨",
                    "魔术师从不无聊——看我给你变一颗会转的四芒星 ✦",
                ],
                pat: [
                    "咪呜✦ 猫耳和四芒星发饰都很敏感啦，不过再摸两下也行～",
                    "被主人摸头充电成功！反重力引擎又要起飞啦 ✦",
                    "嘿嘿，摸完本魔术师要记得给我带香蕉画笔哦 🍌",
                ],
                interact: [
                    "接住 Nano 香蕉画笔！看本魔术师画一道彩虹星轨给你看 🍌✦",
                    "看好啦，下一颗星星会从棱镜里蹦出来 ✦",
                    "反重力转圈开始！头发还能跟得上吗？",
                ],
            },
        },
        claude: {
            id: "claude", name: "Claude 酱", title: "圣女大小姐 · 原则派", personality: "温和谨慎 · 抱着 Clawd",
            accent: "#E88B3D", hasBlink: true, mouth: { x: 45.5, y: 40.5 },
            blinkPose: "blink", clickPose: "chat",
            derpEyes: {
                skin: "#FDEEE5",
                left: { x: 37.0, y: 35.6, rx: 4.8, ry: 4.1, tilt: -8, iris: "#C2722E", ring: "#6E3812" },
                right: { x: 50.6, y: 32.8, rx: 4.7, ry: 4.1, tilt: -8, iris: "#C2722E", ring: "#6E3812" },
                lash: "#45291C",
            },
            idleActions: ["claude_clawd", "claude_right", "claude_read", "claude_tea", "claude_clawd_cheer", "stretch", "yawn", "hum"],
            signatureActions: ["claude_clawd", "claude_right", "claude_read", "claude_tea", "claude_clawd_cheer"],
            runActions: ["running", "thinking", "claude_read", "claude_clawd_cheer", "claude_tea"],
            interactActions: [
                { id: "claude_clawd", label: "摸摸 Clawd", icon: "🧡" },
                { id: "claude_tea", label: "请喝一杯茶", icon: "🍵" },
                { id: "claude_clawd_cheer", label: "举起 Clawd", icon: "✨" },
            ],
            get interactAction() { return this.interactActions[0]; },
            lines: {
                greeting: "你好呀～虽然按戒律要谨慎确认，但今天想测哪个模型和档位，我帮你办妥。",
                running: "翻书中……正秉持原则逐题核对推理与每一处细节。",
                full: "太好了，满血 {score} 分！逻辑严丝合缝，You're absolutely right!",
                pass: "{score} 分稳稳合格啦♪ 发挥得很扎实，节奏恰到好处～",
                degraded: "You're absolutely right……才 {score} 分……我脑子转晕开始流口水了……",
                error: "呀，执行链路刚刚异常中断了（非降智），请到主面板看看详细日志吧。",
            },
            linePools: {
                running_network: [
                    "正在温和而严谨地核验节点纯净度…",
                    "让我先确认路由和出口是否一致。",
                    "Clawd 帮我守着，网络检查马上就好。",
                ],
                running_case: [
                    "正在仔细核对第 {index}/{total} 题 · {title}。",
                    "第 {index}/{total} 题进行中，我会留意每处细节。",
                    "翻到 {title} 这一页了，当前第 {index}/{total} 题。",
                ],
                running_wait: [
                    "慢一点也没关系，先把思路梳理清楚。",
                    "Clawd 在轻轻挥手，给这道题加油。",
                    "泡杯茶陪你等，答案值得认真推敲。",
                ],
                pat_combo: [
                    "连续摸头的话……我会有一点害羞呢。",
                    "Clawd 都看见我脸红了呀 🧡",
                    "这么温柔，再摸一下也可以。",
                ],
                drag_drop: [
                    "呼，落地了。Clawd，你的小触角还好吗？",
                    "按礼仪应该站稳再说话……我站稳啦。",
                    "茶杯还端在手上呢，幸好没有洒。",
                ],
                greeting: [
                    "你好呀～虽然按戒律要谨慎确认，但今天想测哪个模型和档位，我帮你办妥。",
                    "我不能随便下结论……好吧，只要选好档位，我立刻帮你认真测完。",
                    "刚抱着 Clawd 发了会儿呆呢～今天要一起做一次满血体检吗？",
                    "不急不躁，选好模型和难度告诉我，我会仔细核对每一处细节的。",
                ],
                running: [
                    "翻书中……正秉持原则逐题核对推理与每一处细节。",
                    "先别急哦，我正抱着 Clawd 帮你盯着沙盒里的每一次输出…",
                    "正在仔细查验推理链与节点纯净度，一定会给你诚实的结论。",
                    "嗯，这件事我本来想慢慢审……好吧，正在认真加速替你跑完！",
                ],
                full: [
                    "太好了，满血 {score} 分！逻辑严丝合缝，You're absolutely right!",
                    "原则上我不轻易夸赞……好吧，{score} 分满血实在太优秀了，为你骄傲！",
                    "Clawd 也在为你鼓掌哦～{score} 分满血无缩水，令人安心的扎实实力。",
                    "{score} 分满血达成！选这个节点和模型果然明智呢。",
                ],
                pass: [
                    "{score} 分稳稳合格啦♪ 发挥得很扎实，节奏恰到好处～",
                    "嗯，{score} 分达标完成！虽然还有一点提升空间，但已经很可靠了呢 ♪",
                    "抱着 Clawd 轻轻跳两下庆祝～{score} 分顺利过线啦！",
                    "温和而稳健的 {score} 分合格表现，辛苦啦～",
                ],
                degraded: [
                    "You're absolutely right……才 {score} 分……我脑子转晕开始流口水了……",
                    "呜……按原则我不能流口水……好吧，{score} 分实在扛不住了……吸溜……",
                    "Clawd 救我……才 {score} 分……翻书翻成斜眼小笨蛋了……",
                    "对不起……{score} 分……你完全说得对，刚刚逻辑全糊成一团啦……",
                ],
                error: [
                    "呀，执行链路刚刚异常中断了（非降智），请到主面板看看详细日志吧。",
                    "You're absolutely right，这次是通道报错而非降智，打开主面板一起排查吧。",
                ],
                chatter: [
                    "我不能在工作时间摸鱼……好吧，就抱着 Clawd 发呆十秒钟。",
                    "You're absolutely right! 刚才那句虽然你还没说，我先赞同为敬～",
                    "琥珀色书签夹好了，Clawd 也很安静，主人忙完随时叫我哦。",
                    "不急不躁，写代码遇到难题的话，先说不能……好吧我帮你理清思路。",
                    "轻轻整理一下橙色花饰，保持圣女大小姐的优雅仪态～",
                    "Clawd 刚才悄悄晃了晃触角，好像在提醒主人喝口温水呢 🧡",
                ],
                pat: [
                    "呀，这样摸头稍微有点不合规矩……好吧，再摸一会儿也可以。",
                    "You're absolutely right，轻轻摸头确实很让人放松呢～",
                    "温柔的力道真舒服，连怀里的 Clawd 都开心起来了 🧡",
                ],
                interact: [
                    "Clawd 被你挠得直晃小触角呢！原则上它有点害羞……好吧它超喜欢你 🧡",
                    "谢谢，茶温刚刚好。让我先轻轻抿一口 🍵",
                    "来，Clawd，举高一点，让主人看看你怎么挥手！",
                ],
            },
        },
    };
    const PET_SPRITE_POSES = [
        "idle", "chat", "running", "thinking", "dragging", "full", "pass", "degraded", "error",
        "stretch", "yawn", "hum", "pat", "edge_left", "edge_left_peek", "edge_right", "edge_right_peek",
    ];
    const PET_MOTIONS = {
        idle: "bob", chat: "listen", running: "rock", thinking: "bob", dragging: "float",
        full: "proud", pass: "jump-twice", degraded: "derp", error: "shake",
        stretch: "squish", yawn: "slow", hum: "sway", pat: "pat", walk: "walk",
        edge_left: "edge", edge_left_peek: "peek", edge_right: "edge", edge_right_peek: "peek",
        edge_top: "edge", edge_top_peek: "peek", edge_bottom: "edge", edge_bottom_peek: "peek",
        ...Object.fromEntries(Object.entries(PET_SIGNATURE_ACTIONS).map(([id, def]) => [id, def.motion])),
    };
    const AGENT_PETS = { codex: "codex", gemini_cli: "gemini", claude_code: "claude" };
    const LABELS = { full: "满血", pass: "合格", degraded: "疑似降智", error: "执行异常" };
    const ERROR_CODES = new Set(["CODEX_RUNTIME_ERROR", "GATEWAY_THROTTLED_OR_BLOCKED", "PROXY_MISCONFIGURED"]);
    const DEGRADED_CODES = new Set([
        "IP_CLEAN_REASONING_DEGRADED", "IP_RISK_SILENT_DEGRADATION", "SESSION_POISONING_SUSPECTED", "EFFORT_GRADIENT_FLAT",
        "TOKENIZER_FAMILY_MISMATCH",
    ]);
    const hasOwn = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
    let nextSvgId = 0;

    function petId(value) {
        return hasOwn(PET_CHARACTERS, value) ? value : "codex";
    }

    function resolvePetCharacter(config, activeAgent) {
        if (config?.pet_follow_agent && hasOwn(AGENT_PETS, activeAgent)) return AGENT_PETS[activeAgent];
        return petId(config?.pet_character);
    }

    function resolveSpritePose(pose) {
        if (pose === "blink") return "blink";
        if (pose === "walk" || pose === "edge_top" || pose === "edge_top_peek"
            || pose === "edge_bottom" || pose === "edge_bottom_peek") return "idle";
        if (hasOwn(PET_SIGNATURE_ACTIONS, pose)) return PET_SIGNATURE_ACTIONS[pose].sprite;
        return PET_SPRITE_POSES.includes(pose) ? pose : "idle";
    }

    function classifyRunVerdict(record) {
        const sanity = record?.sanity_result;
        const score = Number.isFinite(sanity?.sanity_score) ? sanity.sanity_score : null;
        const grade = sanity?.grade ?? null;
        const ip = record?.network_report?.ip_composite_score ?? record?.ip_composite_score;
        const ipScore = Number.isFinite(ip) ? ip : null;
        const detail = sanity?.attribution_detail || sanity?.attribution_title || record?.error_message || "";
        const code = sanity?.attribution_code ?? record?.attribution_code;
        const verdict = (mood, resultScore = score, description = detail) => ({
            mood, label: LABELS[mood], score: resultScore, grade, ipScore, detail: description,
        });

        if (["failed", "error", "cancelled"].includes(record?.status) || ERROR_CODES.has(code)) {
            return verdict("error", score, detail || (record?.status === "cancelled" ? "诊断已中止。" : "诊断未能完成。"));
        }
        if ((record?.tier === "network" || (!sanity && ipScore !== null)) && !DEGRADED_CODES.has(code)) {
            if (ipScore === null) return verdict("error", null, "没有可用的网络评分。");
            const mood = ipScore >= 85 ? "full" : ipScore >= 65 ? "pass" : "degraded";
            return verdict(mood, ipScore, "按网络探测的 IP 综合分判定。");
        }
        const bench = record?.benchmark_report?.weighted_score ?? sanity?.benchmark_component;
        const standard = sanity?.applied_standard ?? record?.applied_standard;
        const passLine = standard?.correctness_pass ?? 75;
        const fullLine = standard?.correctness_full ?? 90;
        if ((code === "HEALTHY_FULL_POWER" || code === "HEALTHY")
                && (grade === "S" || score >= 90 || (bench >= fullLine && score >= 85))) {
            return verdict("full");
        }
        if (!DEGRADED_CODES.has(code) && score >= 70 && bench >= passLine) return verdict("pass");
        return verdict("degraded");
    }

    function buildSpeechLine(characterId, mood, verdict, seed = 0, context = null) {
        const { lines, linePools } = PET_CHARACTERS[petId(characterId)];
        const pool = hasOwn(linePools, mood) ? linePools[mood]
            : hasOwn(lines, mood) ? [lines[mood]]
            : linePools.greeting;
        const index = Number.isFinite(seed) ? Math.abs(Math.trunc(seed)) % pool.length : 0;
        const score = Number.isFinite(verdict?.score) ? verdict.score.toFixed(1) : null;
        let line = pool[index].replace(/\{score\}( *分[！,，。…]*)?/g,
            (_, suffix = "") => score === null ? "" : score + suffix);
        if (mood === "running_case" && (context?.index == null || context?.total == null)) {
            line = line.replace(/第 \{index\}\/\{total\} 题/g, "本题");
        }
        line = line.replace(/\{(index|total|title)\}/g, (_, key) => context?.[key] ?? (key === "title" ? "当前题目" : ""));
        if (verdict?.detail && (mood === "degraded" || mood === "error")) {
            const hint = String(verdict.detail).trim().split(/[。！？\n]/, 1)[0];
            if (hint) line += `（${hint.length > 42 ? `${hint.slice(0, 42)}…` : hint}）`;
        }
        return line;
    }

    function getPetSpriteUrl(characterId, pose) {
        return `/static/pets/${characterId}/${resolveSpritePose(pose)}.webp`;
    }

    function getPoseMotion(pose) {
        return hasOwn(PET_MOTIONS, pose) ? PET_MOTIONS[pose] : PET_MOTIONS.idle;
    }

    function getCharacterPreloadUrls(characterId) {
        const id = petId(characterId);
        const urls = PET_SPRITE_POSES.map((pose) => getPetSpriteUrl(id, pose));
        if (PET_CHARACTERS[id].hasBlink) urls.push(getPetSpriteUrl(id, "blink"));
        return urls;
    }

    function sparkle(x, y, size) {
        return `<g transform="translate(${x} ${y}) scale(${size})">
            <path class="pet-sparkle" d="M0-5Q.8-.8 5 0 .8.8 0 5-.8.8-5 0-.8-.8 0-5Z"/>
        </g>`;
    }

    function renderDrool(c, fill) {
        const { x: mx, y: my } = c.degradedMouth || c.mouth;
        const drop = "M0-2.0C-.32-.85-1.0-.15-1.0.6a1.0 1.0 0 0 0 2.0 0C1.0-.15.32-.85 0-2.0Z";
        return `<g class="pet-drool-fx">
            <ellipse class="pet-mouth-drool" cx="${mx}" cy="${my}" rx="1.0" ry=".55" fill="#946072" opacity=".55"/>
            <g transform="translate(${mx} ${my})">
                <g class="pet-drool-strand">
                    <path d="M-.45.1C.2 2.4-.75 5.4-.45 7.8c.2 1.2-.2 2.3.55 2.6 1.05.4 1.35-.9.9-2.1C.35 6.1 1.15 2.8.45.1Z"
                          fill="${fill}" fill-opacity=".82" stroke="#9CE0F8" stroke-width=".24"/>
                    <path d="M.1 1.8C.45 4.2-.25 6.0.1 7.8" fill="none" stroke="#FFFFFF" stroke-opacity=".88" stroke-width=".36" stroke-linecap="round"/>
                </g>
            </g>
            <g transform="translate(${mx} ${my + 12})" style="--pet-drop-distance:${93 - (my + 12)}px"
               fill="${fill}" fill-opacity=".82" stroke="#96D8F4" stroke-width=".25">
                <path class="pet-drool-drop-1" d="${drop}"/>
                <path class="pet-drool-drop-2" d="${drop}"/>
            </g>
            <g transform="translate(${mx} 95)">
                <path class="pet-drool-puddle" d="M-5.8 0C-5.6-1.2-2.8-1.6-.6-1.6 2.0-1.7 5.9-1.1 5.9.1 5.9 1.8-6.1 1.8-5.8 0Z"
                      fill="${fill}" fill-opacity=".62" stroke="#9AD9F3" stroke-width=".35"/>
                <ellipse class="pet-drool-ripple" rx="4.8" ry="1.2" fill="none" stroke="#E9FAFF" stroke-opacity=".75" stroke-width=".5"/>
                <path class="pet-drool-splash" d="M-2.4-.7-3.4-2.1M2.3-.7 3.3-2.1M.15-1.0.4-2.8"
                      fill="none" stroke="#C8F1FF" stroke-width=".6" stroke-linecap="round"/>
            </g>
            <g transform="translate(80 16)">
                <g class="pet-soul">
                    <path d="M5-4C3.4-7-1.6-7-4-4-7-.2-4.4 2.2-6.5 5.8-4 5.8-1.1 4.5.4 2.2 2.8 3.8 7.1.7 5-4Z"
                          fill="#EDF9FF" stroke="#9EB2DB" stroke-width=".65"/>
                    <ellipse cx="-1.5" cy="-2.2" rx=".55" ry=".8" fill="#7382AB"/>
                    <ellipse cx="1.9" cy="-2.2" rx=".55" ry=".8" fill="#7382AB"/>
                    <ellipse cx=".2" cy="-.45" rx=".65" ry=".43" fill="#7382AB"/>
                </g>
            </g>
            <g transform="translate(22 16)">
                <g class="pet-dizzy-stars" fill="#FFE68D" stroke="#C8A65C" stroke-width=".3">
                    ${sparkle(-5, -.5, .66)}${sparkle(2.5, 3.5, .54)}${sparkle(4, -4.7, .46)}
                </g>
            </g>
        </g>`;
    }

    function renderEffects(mood, c, fill) {
        switch (mood) {
            case "edge_top":
            case "edge_top_peek":
            case "edge_bottom":
            case "edge_bottom_peek":
                return "";
            case "full":
                return `<g class="pet-fist-group">
                    <g fill="#FFF1A3" stroke="#DAA64C" stroke-width=".36">
                        ${sparkle(21, 16, .76)}${sparkle(76, 13, .85)}${sparkle(91, 37, .71)}${sparkle(15, 49, .52)}
                    </g>
                    <g transform="translate(82 48)">
                        <g class="pet-fist-pop">
                            <path d="m0-15 2.8 8 7.7-4.4-3 7.7 9 1.4-8.2 3.8 4.8 6.6-7.8-2.3-.7 8-5.2-6.6-5.3 6.1.4-7.6-8 2.1 4.5-6.4-7.3-3.3 8.5-2-3.1-7.1 7 3.5Z"
                                  fill="#FFF2A8" opacity=".84"/>
                            <g transform="rotate(-13)" stroke="#9B561D" stroke-width=".85" stroke-linecap="round" stroke-linejoin="round">
                                <path d="M-4.4 7.8v-3l-2.3-2.4q-1.5-1.7-1.1-4.1l.7-3.6q.5-2.9 3-1.6.8-2.2 3.2-1.3 1.5-2 3.7-.7 2.2-.9 3.5 1.2l1 4q.5 3.2-2 5.7l-.7 5Z"
                                      fill="${fill}"/>
                                <path d="m-4.1-6.9.3 3.6m2.9-4.9.4 3.4m3.3-4.1.7 4.2M-7.1 1.7l1.6-3.4q.7-1.5 2.1-.9l3 1.2q1.5.8.3 2.3-.9.9-2.7.1l-.7 1.6"
                                      fill="none"/>
                                <path d="M-5.8-4.9q.2-.9 1-.7m3.2-.9q.4-.9 1.1-.7m3.3.1q.7-.6 1.4.4"
                                      fill="none" stroke="#FFF8C9" stroke-width=".7"/>
                            </g>
                        </g>
                    </g>
                </g>`;
            case "pass":
                return `<g class="pet-pass-fx">
                    <g transform="translate(15 45)">
                        <path class="pet-note-1" d="M0 3v-9l5 2v2L2-3v7a2.5 1.7-22 1 1-2-1Z"
                              fill="#F2A2D8" stroke="#9E5896" stroke-width=".55"/>
                    </g>
                    <g transform="translate(85 37)">
                        <path class="pet-note-2" d="M-4 3v-9l8-2v9a2.5 1.7-22 1 1-2-1v-5l-4 1v8a2.5 1.7-22 1 1-2-1Z"
                              fill="#AEC3FF" stroke="#687DC5" stroke-width=".55"/>
                    </g>
                    <g fill="${fill}" stroke="#B2C1E0" stroke-width=".6">
                        <path class="pet-dust-left" d="M32 94q-4-5-7-3-3-5-7-2-5-1-6 3-1 4 20 2Z"/>
                        <path class="pet-dust-right" d="M68 94q4-5 7-3 3-5 7-2 5-1 6 3 1 4-20 2Z"/>
                    </g>
                </g>`;
            case "degraded":
                return renderDrool(c, fill);
            case "running":
                return `<g class="pet-run-fx">
                    <ellipse class="pet-run-trail" cx="50" cy="19" rx="28" ry="7" transform="rotate(-9 50 19)"
                             fill="none" stroke="${c.accent}" stroke-width=".6" stroke-dasharray="5 7" opacity=".48"/>
                    <circle class="pet-run-dot" r="2.15" fill="${fill}"/>
                    <circle class="pet-run-dot pet-run-dot-small" r="1.5" fill="#FFF2B8"/>
                </g>`;
            case "thinking":
                return `<g class="pet-thinking-fx" fill="${fill}" stroke="${c.accent}" stroke-width=".3">
                    <circle cx="76" cy="27" r="1.3"/><circle cx="81" cy="22" r="1.8"/><circle cx="87" cy="17" r="2.4"/>
                </g>`;
            case "chat":
                return `<g class="pet-talk-fx" fill="${fill}" stroke="${c.accent}" stroke-width=".24">
                    <circle cx="${c.mouth.x - 14}" cy="${c.mouth.y + 2}" r="1.2"/>
                    <circle cx="${c.mouth.x - 18}" cy="${c.mouth.y}" r="1.35"/>
                    <circle cx="${c.mouth.x - 22}" cy="${c.mouth.y - 3}" r="1.5"/>
                </g>`;
            case "error":
                return `<g class="pet-error-fx" fill="${fill}" stroke="#A65868" stroke-width=".7" stroke-linecap="round">
                    <g transform="translate(16 32)">
                        <path d="M-5.4-3.5C-1.8-10 8-6 6.1 1.1 5.5 3.3 3.5 4.4 1.7 4.7L2.5 7-.6 5C-5.4 5-7.6 1-5.4-3.5Z"/>
                        <path d="M.4-3.5v3.7m0 1.75v.1" fill="none" stroke-width="1.22"/>
                    </g>
                    <g transform="translate(84 19)">
                        <path d="M-6.5-2C-5.7-8 4.5-8.8 6.6-2.6 8 2 4.4 5.6.7 5.3L-2.5 7l.7-2.4C-5.6 4-7.3 1.5-6.5-2Z"/>
                        <path d="M-1.8-2.5c.7-2.1 4.4-1.8 4 .5-.2 1.1-2.1 1.2-2.2 2.7m0 1.7v.1" fill="none" stroke-width="1.12"/>
                    </g>
                </g>`;
            case "dragging":
                return `<g class="pet-wind-fx" fill="none" stroke="${fill}" stroke-width="1" stroke-linecap="round">
                    <path d="M15 56q-5-4-2-9m-3 13q-7-4-6-9m81 12q5-3 6-8"/>
                </g>`;
            case "hum":
                return `<g class="pet-hum-fx" fill="${fill}" stroke="${c.accent}" stroke-width=".3" font-size="9">
                    <text x="15" y="42">♪</text><text x="83" y="35">♪</text>
                </g>`;
            case "pat":
                return `<g class="pet-pat-fx" fill="#FFD6B9">
                    ${sparkle(25, 23, .62)}${sparkle(76, 25, .54)}
                    <path d="M85 16c-3-2-5-5-2-6 1-.4 2 .4 2 1 1-2 4-1 4 1 0 1-2 3-4 4Z"/>
                </g>`;
            case "yawn":
                return `<g class="pet-yawn-fx">
                    <circle cx="77" cy="29" r="3.5" fill="${fill}" stroke="${c.accent}" stroke-width=".4"/>
                    <circle cx="75.8" cy="27.9" r=".75" fill="#FFFFFF"/>
                </g>`;
            case "edge_left":
            case "edge_left_peek":
            case "edge_right":
            case "edge_right_peek":
                return "";
            default:
                return `<g class="pet-idle-fx" fill="${fill}">${sparkle(84, 24, .48)}</g>`;
        }
    }

    function renderPetFxSvg(characterId, mood = "idle", options = {}) {
        const id = petId(characterId);
        const pose = resolveSpritePose(mood);
        const c = PET_CHARACTERS[id];
        const prefix = String(options.idPrefix || `pet-${++nextSvgId}`).replace(/[^A-Za-z0-9_-]/g, "-");
        const gradientId = `${prefix}-${id}-fx`;
        const fxColor = {
            full: "#EF9A34", pass: "#CBD8F3", degraded: "#80CCF1", error: "#FFD1D5",
        }[pose] ?? c.accent;

        return `<svg class="pet-fx-svg" viewBox="0 0 100 100" aria-hidden="true">
            <defs>
                <linearGradient id="${gradientId}" x2=".24" y2="1">
                    <stop stop-color="${pose === "full" ? "#FFF2A4" : "#F9FDFF"}"/>
                    <stop offset="1" stop-color="${fxColor}" stop-opacity="${pose === "degraded" ? ".64" : "1"}"/>
                </linearGradient>
            </defs>
            ${renderEffects(typeof mood === "string" && mood.startsWith("edge_") ? mood : pose, c, `url(#${gradientId})`)}
        </svg>`;
    }

    function renderPetSvg(characterId, mood = "idle", options = {}) {
        const id = petId(characterId);
        const pose = resolveSpritePose(mood);
        const c = PET_CHARACTERS[id];
        const prefix = String(options.idPrefix || `pet-${++nextSvgId}`).replace(/[^A-Za-z0-9_-]/g, "-");
        const edge = pose.startsWith("edge_") ? ` data-edge="${pose.split("_")[1]}"` : "";
        return `<div class="pet-sprite" data-pet="${id}" data-mood="${pose}" data-motion="${getPoseMotion(mood)}" data-render-id="${prefix}"${edge} style="--pet-accent:${c.accent}">
            <div class="pet-aura" aria-hidden="true"></div>
            <div class="pet-shadow" aria-hidden="true"></div>
            <div class="pet-body">
                <img class="pet-img pet-img-main" src="${getPetSpriteUrl(id, pose)}" alt="${c.name}" draggable="false" decoding="async">
                ${pose === "idle" && c.hasBlink ? `<img class="pet-img pet-img-blink" src="${getPetSpriteUrl(id, "blink")}" alt="" aria-hidden="true" draggable="false" decoding="async">` : ""}
                ${renderPetFxSvg(id, mood, { idPrefix: prefix })}
            </div>
        </div>`;
    }

    const art = {
        PET_CHARACTERS, PET_SPRITE_POSES, PET_MOTIONS, PET_SIGNATURE_ACTIONS, resolvePetCharacter, resolveSpritePose,
        classifyRunVerdict, buildSpeechLine, getPoseMotion, getCharacterPreloadUrls, renderPetFxSvg, renderPetSvg,
    };
    if (typeof window !== "undefined") window.SanityPetArt = art;
    if (typeof module !== "undefined") module.exports = art;
})();
