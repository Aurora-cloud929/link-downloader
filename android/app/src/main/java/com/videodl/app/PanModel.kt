package com.videodl.app

import android.app.Application
import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.state.ToggleableState
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import androidx.lifecycle.viewModelScope
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.atomic.AtomicLong

val PAN_PROVIDERS = linkedMapOf("baidu" to "百度网盘", "quark" to "夸克网盘", "pan123" to "123云盘", "mega" to "Mega",
    "torrent" to "BT 种子",          // 磁力链接 / 种子文件（2.7.0），也由网盘引擎下载
    "telegram" to "Telegram")       // Telegram 频道也由网盘引擎解析和下载（TgModel.kt）
val PAN_LOGIN_PROVIDERS = listOf("baidu", "quark", "pan123")
val PAN_LOGOS = mapOf("baidu" to "brand_baidupan", "quark" to "brand_quark", "pan123" to "brand_123pan", "mega" to "brand_mega",
    "torrent" to "magnet", "telegram" to "brand_telegram")

/** 网盘分享里的一个文件 / 文件夹（文件树的一行）。state：勾选状态，文件夹可能是「部分勾选」。 */
class PanNode(val entry: JSONObject, val depth: Int, val parent: PanNode?) {
    val id: String = entry.optString("id")
    val name: String = entry.optString("name")
    val lname = name.lowercase()            // 搜索用
    val isDir = entry.optBoolean("isDir")
    val size = entry.optLong("size", -1)
    var state by mutableStateOf(ToggleableState.On)
    /** 还没读出来的内容算不算勾选：最后一次整个勾上 / 取消这个文件夹时的状态（文件夹读到一半时用） */
    var restState = ToggleableState.On
    var expanded by mutableStateOf(false)
    var loading by mutableStateOf(false)
    /** 大文件夹读取中显示的进度，如「读取中 300/4236」 */
    var loadNote by mutableStateOf("")
    var loaded = false
    val children = mutableStateListOf<PanNode>()
    /** 名字一行放不下（被省略了）/ 点开显示了完整的名字 */
    var nameCut by mutableStateOf(false)
    var nameOpen by mutableStateOf(false)
}

/** 首页里的一个网盘分享。state：opening 打开中 / password 要提取码 / error 出错 / list 文件列表 */
class PanShare(val seq: Long, val link: JSONObject) {
    val provider: String = link.optString("provider")
    val linkId: String = link.optString("id")
    var state by mutableStateOf("opening")
    var error by mutableStateOf("")
    var pwd by mutableStateOf(link.optString("pwd"))
    var pwdLabel by mutableStateOf("提取码")
    var pwdWrong by mutableStateOf(false)
    var title by mutableStateOf(link.optString("url"))
    var note by mutableStateOf("")
    var session = ""
    val roots = mutableStateListOf<PanNode>()
    var adding by mutableStateOf(false)
    var addNote by mutableStateOf("")
    val batchIds = mutableStateListOf<Long>()
    var req = 0L
    /** 搜索文件名（文件太多时）：搜索词；没点开过的文件夹第一次搜的时候一次读完（listTree） */
    var query by mutableStateOf("")
    var treeReq = 0L
    var treeLoading by mutableStateOf(false)
    var treeNote by mutableStateOf("")
    val treeAsked = HashSet<String>()
    val autoOpen = ArrayList<PanNode>()     // 搜索时自动展开的文件夹（清空搜索时收回去）
    val q get() = query.trim().lowercase()
    val name get() = PAN_PROVIDERS[provider] ?: link.optString("providerName", "网盘")
    val key get() = "$provider:$linkId"

    /** 分享链接（有提取码时带上 pwd=，以后重新解析不用再输入） */
    fun shareUrl(): String {
        val url = link.optString("url")
        return if (pwd.isNotEmpty() && provider != "mega" && "pwd=" !in url) url + (if ("?" in url) "&" else "?") + "pwd=$pwd" else url
    }
}

/** 一次「下载」= 一个批次（网盘引擎里的一批任务）。 */
class PanBatch(val id: Long, val provider: String, val title: String, val url: String, val saveDir: String,
               val taskIds: List<String>, val ts: Long, state: String) {
    var state by mutableStateOf(state)          // active / done
    val name get() = PAN_PROVIDERS[provider] ?: provider

    fun tasks() = taskIds.mapNotNull { PanEngine.tasks[it] }

    fun toJson(): JSONObject = JSONObject().put("id", id).put("provider", provider).put("title", title).put("url", url)
        .put("saveDir", saveDir).put("taskIds", JSONArray(taskIds)).put("ts", ts).put("state", state)

    companion object {
        fun from(o: JSONObject) = PanBatch(o.getLong("id"), o.optString("provider"), o.optString("title"), o.optString("url"),
            o.optString("saveDir"), o.optJSONArray("taskIds")?.let { a -> List(a.length()) { a.getString(it) } } ?: emptyList(),
            o.optLong("ts"), o.optString("state", "active"))
    }
}

/** total / done 数的是任务；files 数的是文件（BT 种子一个任务里有好几个文件） */
data class BatchStats(val total: Int, val done: Int, val failed: Int, val running: Int, val queued: Int, val paused: Int,
                      val size: Long, val downloaded: Long, val speed: Long, val verified: Int, val phase: String,
                      val files: Int = total) {
    val active get() = running + queued
    val progress get() = if (size > 0) (downloaded.toFloat() / size).coerceIn(0f, 1f) else if (total > 0 && done == total) 1f else 0f
    val eta get() = if (speed > 0 && size > downloaded) (size - downloaded) / speed else 0L
}

data class PanAccount(val provider: String, val name: String, val loggedIn: Boolean, val nickname: String, val vip: String,
                      val note: String, val expiresAt: Long)

/** 正在扫码登录的网盘（界面据此显示二维码窗口） */
class PanLogin(val provider: String) {
    var qrId by mutableStateOf("")
    var image by mutableStateOf<androidx.compose.ui.graphics.ImageBitmap?>(null)
    var png: ByteArray? = null
    var hint by mutableStateOf("")
    var status by mutableStateOf("正在获取二维码…")
    var expired by mutableStateOf(false)
    val name get() = PAN_PROVIDERS[provider] ?: provider
}

/** 首页 / 下载页 / 设置里和网盘有关的状态与操作（MainViewModel 持有一份）。 */
class PanModel(private val vm: MainViewModel, private val app: Application) {
    val shares = mutableStateListOf<PanShare>()
    val batches = mutableStateListOf<PanBatch>()
    var accounts by mutableStateOf(listOf<PanAccount>())
        private set
    var login by mutableStateOf<PanLogin?>(null)
    var captcha by mutableStateOf<JSONObject?>(null)
    private val seq = AtomicLong(1)
    private val prefs = app.getSharedPreferences("pan", Context.MODE_PRIVATE)
    private var started = false
    private val warned = HashMap<Long, Int>()

    companion object {
        private val PAN_URL = Regex("^(?:https?://(?:(?:pan|yun)\\.baidu\\.com/(?:s/|share/|wap/)|pan\\.quark\\.cn/s/" +
            "|(?:www\\.)?(?:123pan\\.com|123pan\\.cn|123684\\.com|123865\\.com|123912\\.com|123592\\.com)/s/" +
            "|\\d+\\.share\\.123pan\\.cn/|mega\\.(?:nz|co\\.nz|io)/)" +
            "|magnet:\\?|https?://[^?#\\s]+\\.torrent(?:[?#]|$))", RegexOption.IGNORE_CASE)      // 磁力 / 种子网址交给 BT
        private val PAN_TEXT = Regex("(?:pan|yun)\\.baidu\\.com/|pan\\.quark\\.cn/s/|123pan\\.c(?:om|n)|123684\\.com|123865\\.com" +
            "|123912\\.com|123592\\.com|mega\\.(?:nz|co\\.nz|io)/|magnet:\\?|\\.torrent\\b", RegexOption.IGNORE_CASE)

        fun isPanUrl(url: String) = PAN_URL.containsMatchIn(url)
        fun hasPanLink(text: String) = PAN_TEXT.containsMatchIn(text)
    }

    init {
        runCatching {
            val arr = JSONArray(prefs.getString("batches", "[]"))
            for (i in 0 until arr.length()) batches.add(PanBatch.from(arr.getJSONObject(i)))
        }
        PanEngine.onTasks = { checkBatches() }
        PanEngine.onCaptcha = { fetchCaptcha() }
        PanEngine.onAddProgress = { p ->
            val sid = p.optString("sessionId")
            shares.firstOrNull { it.adding && it.session == sid }?.let {
                it.addNote = "正在读取文件夹：已读 ${p.optInt("folders")} 个，找到 ${p.optInt("files")} 个文件"
            }
            shares.firstOrNull { it.treeLoading && it.session == sid }?.let {      // 搜索时读取全部文件夹
                it.treeNote = "正在读取文件夹：已读 ${p.optInt("folders")} 个…"
            }
        }
        PanEngine.onListProgress = { onListProgress(it) }
        PanEngine.onTgScanProgress = { vm.tg.onScanProgress(it) }
        PanEngine.onReady = { onReady() }
        PanEngine.start(app)
    }

    private fun onReady() {
        refreshAccounts()
        vm.tg.onReady()
        if (!started) {
            started = true
            // 上次就已经全部下完的批次：和视频一样，重新打开 App 后不再列在「下载」页
            batches.filter { it.state == "done" }.forEach {
                PanEngine.call("removeMany", JSONObject().put("ids", JSONArray(it.taskIds)).put("deleteFile", false))
                batches.remove(it)
            }
            saveBatches()
        }
    }

    /** Telegram 的一批下载（TgModel.download）也放进这里，和网盘的批次一起显示进度 */
    fun addBatch(b: PanBatch) {
        batches.add(b)
        saveBatches()
    }

    private fun saveBatches() {
        prefs.edit().putString("batches", JSONArray(batches.map { it.toJson() }).toString()).apply()
    }

    // ---------------------------------------------------------------- 首页：分享卡片
    /** 加入识别到的分享（已经在列表里的不重复加），返回新加的个数 */
    fun addShares(links: List<JSONObject>): Int {
        var n = 0
        for (link in links) {
            val key = "${link.optString("provider")}:${link.optString("id")}"
            val old = shares.firstOrNull { it.key == key }
            if (old != null) {
                if (old.state in setOf("error", "password")) open(old, link.optString("pwd").ifEmpty { old.pwd })
                continue
            }
            val s = PanShare(seq.getAndIncrement(), link)
            shares.add(n, s)
            open(s)
            n++
        }
        return n
    }

    fun open(s: PanShare, pwd: String = s.pwd) {
        s.pwd = pwd
        s.state = "opening"
        s.error = ""
        if (s.treeReq != 0L) PanEngine.cancel(s.treeReq)
        s.treeReq = 0
        s.treeLoading = false
        if (s.session.isNotEmpty()) PanEngine.call("closeShare", JSONObject().put("sessionId", s.session))
        s.session = ""
        s.req = PanEngine.call("openShare", JSONObject().put("link", s.link).put("pwd", pwd)) { r, e ->
            s.req = 0
            val res = r as? JSONObject
            when {
                e.isNotEmpty() || res == null -> { s.state = "error"; s.error = e.ifEmpty { "打开分享失败" } }
                res.optBoolean("needPassword") -> {
                    s.state = "password"
                    s.pwdLabel = res.optString("passwordLabel").ifEmpty { "提取码" }
                    s.pwdWrong = res.optBoolean("wrongPassword")
                }
                else -> {
                    s.session = res.optString("sessionId")
                    s.note = res.optString("downloadNote")
                    val entries = res.optJSONArray("entries") ?: JSONArray()
                    s.roots.clear()
                    for (i in 0 until entries.length()) s.roots.add(PanNode(entries.getJSONObject(i), 0, null))
                    s.query = ""
                    s.treeNote = ""
                    s.treeAsked.clear()
                    s.autoOpen.clear()
                    s.title = res.optString("title").ifEmpty { s.roots.firstOrNull()?.name ?: s.link.optString("url") }
                    s.state = "list"
                    recordParse(s)
                }
            }
        }
    }

    /** 分享打开成功：记一条解析记录（历史记录页 + 网盘分区，以后点一下就能重新解析） */
    private fun recordParse(s: PanShare) {
        val files = s.roots.filter { !it.isDir }
        val dirs = s.roots.size - files.size
        val size = files.sumOf { maxOf(0L, it.size) }
        val info = listOfNotNull(if (dirs > 0) "$dirs 个文件夹" else null, if (files.isNotEmpty()) "${files.size} 个文件" else null,
            if (size > 0) fmtSize(size) else null).joinToString(" · ")
        vm.viewModelScope.launch(Dispatchers.IO) {
            runCatching {
                PyBridge.parseAdd("pan", "pan:${s.provider}:${s.linkId}", s.title, s.name, "", s.shareUrl(), info, s.roots.size, size)
            }
            vm.afterParseRecorded()
        }
    }

    fun remove(s: PanShare) {
        if (s.req != 0L) PanEngine.cancel(s.req)
        if (s.treeReq != 0L) PanEngine.cancel(s.treeReq)
        if (s.session.isNotEmpty()) PanEngine.call("closeShare", JSONObject().put("sessionId", s.session))
        shares.remove(s)
    }

    fun clear() = shares.toList().forEach { remove(it) }

    // ---- 文件树
    fun expand(s: PanShare, n: PanNode) {
        if (!n.isDir) return
        n.expanded = !n.expanded
        if (!n.expanded || n.loaded || n.loading) return
        n.loading = true
        n.loadNote = ""
        PanEngine.call("listDir", JSONObject().put("sessionId", s.session).put("dirId", n.id)) { r, e ->
            n.loading = false
            n.loadNote = ""
            if (e.isNotEmpty()) {
                n.expanded = false
                n.children.clear()
                if (n.state == ToggleableState.Indeterminate) n.state = n.restState
                vm.toast("读取文件夹失败：$e")
                if ("过期" in e) open(s)
                return@call
            }
            n.loaded = true
            // 大文件夹先显示了第一页（见 onListProgress）：那些行原样留着（勾选、展开都不变），后面的接上
            val arr = r as? JSONArray ?: JSONArray()
            val old = n.children.associateBy { it.id }
            val all = List(arr.length()) { i ->
                val o = arr.getJSONObject(i)
                old[o.optString("id")] ?: child(n, o)
            }
            n.children.clear()
            n.children.addAll(all)
            if (old.isNotEmpty()) updateUp(n)
        }
    }

    private fun child(parent: PanNode, o: JSONObject) =
        PanNode(o, parent.depth + 1, parent).also { it.state = parent.restState; it.restState = parent.restState }

    /** 大文件夹（几千个文件）要分很多页读：第一页一到就先显示出来，之后在文件夹那一行显示读到了多少 */
    private fun onListProgress(p: JSONObject) {
        val sid = p.optString("sessionId")
        val s = shares.firstOrNull { it.session.isNotEmpty() && it.session == sid } ?: return
        val n = findNode(s.roots, p.optString("dirId")) ?: return
        if (!n.loading || n.loaded) return
        val loaded = p.optInt("loaded")
        val total = p.optInt("total")
        n.loadNote = if (total > 0) "读取中 $loaded/$total" else "读取中 $loaded 项"
        val arr = p.optJSONArray("entries") ?: return
        if (n.children.isNotEmpty()) return
        for (i in 0 until arr.length()) n.children.add(child(n, arr.getJSONObject(i)))
    }

    private fun findNode(list: List<PanNode>, id: String): PanNode? {
        for (n in list) {
            if (n.id == id) return n
            if (n.children.isNotEmpty()) findNode(n.children, id)?.let { return it }
        }
        return null
    }

    fun toggle(n: PanNode) {
        setDown(n, if (n.state == ToggleableState.On) ToggleableState.Off else ToggleableState.On)
        updateUp(n.parent)
    }

    private fun setDown(n: PanNode, st: ToggleableState) {
        n.state = st
        n.restState = st
        n.children.forEach { setDown(it, st) }
    }

    private fun updateUp(p: PanNode?) {
        if (p == null || p.children.isEmpty()) return
        p.state = when {
            p.children.all { it.state == ToggleableState.On } -> ToggleableState.On
            p.children.all { it.state == ToggleableState.Off } -> ToggleableState.Off
            else -> ToggleableState.Indeterminate
        }
        updateUp(p.parent)
    }

    /** 全选 / 全不选；搜索时只管搜到的那些 */
    fun setAll(s: PanShare, on: Boolean) {
        val st = if (on) ToggleableState.On else ToggleableState.Off
        if (s.q.isEmpty()) s.roots.forEach { setDown(it, st) }
        else matches(s).forEach { setDown(it, st); updateUp(it.parent) }
    }

    // ---- 搜索（网盘文件太多时按文件名找）
    fun search(s: PanShare, text: String) {
        s.query = text
        if (s.q.isEmpty()) {
            s.autoOpen.forEach { it.expanded = false }
            s.autoOpen.clear()
            return
        }
        // 还没读过的文件夹（每一层）一次读完，读完再搜一遍
        val need = unloadedDirs(s.roots, ArrayList()).filter { it !in s.treeAsked }
        if (need.isNotEmpty() && s.treeReq == 0L && s.session.isNotEmpty()) {
            s.treeAsked.addAll(need)
            s.treeLoading = true
            s.treeNote = "正在读取文件夹…"
            s.treeReq = PanEngine.call("listTree", JSONObject().put("sessionId", s.session).put("ids", JSONArray(need))) { r, e ->
                s.treeReq = 0
                s.treeLoading = false
                if (e.isNotEmpty()) {
                    s.treeNote = "有的文件夹没读出来：$e"
                    return@call
                }
                val res = r as? JSONObject ?: JSONObject()
                fill(s.roots, res.optJSONObject("dirs") ?: JSONObject())
                s.treeNote = when {
                    res.optBoolean("truncated") -> "文件太多，只搜了前 2 万个"
                    res.optInt("failed") > 0 -> "${res.optInt("failed")} 个文件夹没读出来"
                    else -> ""
                }
                if (s.q.isNotEmpty()) openHits(s)
            }
        }
        openHits(s)
    }

    private fun unloadedDirs(list: List<PanNode>, out: MutableList<String>): List<String> {
        for (n in list) if (n.isDir) {
            if (n.loaded || n.loading) unloadedDirs(n.children, out) else out.add(n.id)
        }
        return out
    }

    /** 把 listTree 读出来的内容（文件夹 ID → 里面的条目）填进还没读过的文件夹，一层层往下 */
    private fun fill(list: List<PanNode>, dirs: JSONObject) {
        for (n in list) {
            if (!n.isDir) continue
            if (!n.loaded && !n.loading) {
                val arr = dirs.optJSONArray(n.id) ?: continue
                n.loaded = true
                n.children.clear()
                for (i in 0 until arr.length()) n.children.add(child(n, arr.getJSONObject(i)))
            }
            fill(n.children, dirs)
        }
    }

    /** 里面有搜到东西的文件夹自动展开（文件夹本身名字搜到时不往里展开，和电脑版一样） */
    private fun openHits(s: PanShare) {
        val q = s.q
        fun walk(list: List<PanNode>, showAll: Boolean): Boolean {
            var any = false
            for (n in list) {
                val hit = q in n.lname
                val inner = n.children.isNotEmpty() && walk(n.children, showAll || hit)
                if (inner && !hit && !showAll && !n.expanded) {
                    n.expanded = true
                    s.autoOpen.add(n)
                }
                if (hit || inner) any = true
            }
            return any
        }
        walk(s.roots, false)
    }

    /** 搜到的条目（文件夹名字搜到时就是文件夹本身，不再往里找） */
    fun matches(s: PanShare): List<PanNode> {
        val q = s.q
        val out = ArrayList<PanNode>()
        fun walk(list: List<PanNode>) {
            for (n in list) if (q in n.lname) out.add(n) else if (n.isDir) walk(n.children)
        }
        if (q.isNotEmpty()) walk(s.roots)
        return out
    }

    /** 搜到几个（每一层都算，和电脑版一样） */
    fun hitCount(s: PanShare): Int {
        val q = s.q
        fun count(list: List<PanNode>): Int = list.sumOf { (if (q in it.lname) 1 else 0) + count(it.children) }
        return if (q.isEmpty()) 0 else count(s.roots)
    }

    /** 只勾搜到的，别的全部取消 */
    fun selectOnly(s: PanShare) {
        val hits = matches(s)
        s.roots.forEach { setDown(it, ToggleableState.Off) }
        hits.forEach { setDown(it, ToggleableState.On); updateUp(it.parent) }
    }

    /** 勾选的条目（整个勾上的文件夹只给文件夹本身，由引擎展开） */
    fun picked(s: PanShare): List<PanNode> {
        val out = ArrayList<PanNode>()
        fun walk(list: List<PanNode>) {
            for (n in list) when (n.state) {
                ToggleableState.On -> out.add(n)
                ToggleableState.Indeterminate -> walk(n.children)
                else -> {}
            }
        }
        walk(s.roots)
        return out
    }

    /** 文件树里现在能看到的行（展开的文件夹带上里面的内容）。
     *  搜索中：只有名字里有搜索词的和它们的上级文件夹；文件夹名字搜到时里面的照常显示（展开了才看得到） */
    fun visible(s: PanShare): List<PanNode> {
        val out = ArrayList<PanNode>()
        val q = s.q
        if (q.isNotEmpty()) {
            val below = HashSet<PanNode>()      // 里面（任意一层）有搜到的东西的文件夹
            fun mark(list: List<PanNode>): Boolean {
                var any = false
                for (n in list) {
                    val inner = n.children.isNotEmpty() && mark(n.children)
                    if (inner) below.add(n)
                    if (inner || q in n.lname) any = true
                }
                return any
            }
            mark(s.roots)
            fun walk(list: List<PanNode>, showAll: Boolean) {
                for (n in list) {
                    val hit = q in n.lname
                    if (!showAll && !hit && n !in below) continue
                    out.add(n)
                    if (n.expanded) walk(n.children, showAll || hit)
                }
            }
            walk(s.roots, false)
            return out
        }
        fun walk(list: List<PanNode>) {
            for (n in list) {
                out.add(n)
                if (n.expanded) walk(n.children)
            }
        }
        walk(s.roots)
        return out
    }

    // ---- 下载
    /** BT 种子放在「下载/链接解析下载器/BT 种子」（和「网盘」「Telegram」并列），网盘的在「网盘/<网盘名>」 */
    fun saveDir(provider: String) = if (provider == "torrent") File(PanEngine.downloadRoot().parentFile, "BT 种子").path
        else File(PanEngine.downloadRoot(), PAN_PROVIDERS[provider] ?: provider).path

    fun download(s: PanShare) {
        if (s.adding || s.state != "list") return
        // 文件夹还没读完、又只勾了里面的一部分：要等读完才知道勾了哪些
        if (visible(s).any { it.loading && it.state == ToggleableState.Indeterminate }) {
            vm.toast("文件夹还在读取，读完再点下载"); return
        }
        val picked = picked(s)
        if (picked.isEmpty()) { vm.toast("还没有勾选要下载的文件"); return }
        if (s.note.isNotEmpty()) { vm.toast(s.note); return }
        val dir = File(saveDir(s.provider))
        if (!dir.isDirectory && !dir.mkdirs()) {
            vm.toast("没法写入「下载/${Storage.FOLDER}/网盘」：请在系统设置里允许本应用使用存储空间")
            return
        }
        s.adding = true
        s.addNote = "正在添加…"
        // BT：一个种子一个任务，标题就是种子名（下下来就是这个名字的文件夹）
        val title = if (s.provider == "torrent") s.title.ifEmpty { picked[0].name }
            else if (picked.size == 1) picked[0].name else "${s.title.ifEmpty { picked[0].name }} 等 ${picked.size} 项"
        val entries = JSONArray(picked.map { it.entry })
        s.req = PanEngine.call("addShareTasks", JSONObject().put("sessionId", s.session).put("entries", entries)
            .put("saveDir", dir.path)) { r, e ->
            s.req = 0
            s.adding = false
            s.addNote = ""
            if (e.isNotEmpty()) {
                if ("过期" in e) { vm.toast("解析结果过期了，已重新打开分享，请再点一次下载"); open(s) }
                else vm.toast("添加失败：$e")
                return@call
            }
            val res = r as? JSONObject ?: return@call
            val added = res.optJSONArray("added") ?: JSONArray()
            val errors = res.optJSONArray("errors")?.length() ?: 0
            if (added.length() == 0) { vm.toast("没有加入任何文件" + if (errors > 0) "：${res.getJSONArray("errors").getString(0)}" else ""); return@call }
            val ids = List(added.length()) { added.getJSONObject(it).optString("id") }
            for (i in 0 until added.length()) PanTask.from(added.getJSONObject(i)).let { PanEngine.tasks.putIfAbsent(it.id, it) }
            val b = PanBatch(System.currentTimeMillis(), s.provider, title, s.shareUrl(), dir.path, ids, System.currentTimeMillis(), "active")
            if (vm.cloud.wanted) vm.cloud.flagBatch(b.id)        // 开着「同时上传」：下完传到谷歌云盘
            batches.add(b)
            s.batchIds.add(b.id)
            saveBatches()
            DownloadService.start(app)
            vm.toast(if (s.provider == "torrent") "✓ 已开始下载：$title，进度在通知栏"
                     else "✓ 已开始下载 ${ids.size} 个文件，进度在通知栏" + if (errors > 0) "（$errors 个没加进去）" else "")
        }
    }

    // ---------------------------------------------------------------- 批次（下载页）
    fun stats(b: PanBatch): BatchStats {
        val ts = b.tasks()
        var size = 0L; var dl = 0L; var speed = 0L
        for (t in ts) {
            if (t.size > 0) size += t.size
            dl += if (t.status == "completed" && t.size > 0) t.size else maxOf(0L, t.downloaded)
            if (t.status == "running") speed += t.speed
        }
        return BatchStats(ts.size, ts.count { it.status == "completed" }, ts.count { it.status == "failed" },
            ts.count { it.status == "running" }, ts.count { it.status == "queued" }, ts.count { it.status == "paused" },
            size, dl, speed, ts.count { it.verified.isNotEmpty() }, ts.firstOrNull { it.status == "running" && it.phase.isNotEmpty() }?.phase ?: "",
            ts.sumOf { if (it.files > 0) it.files else 1 })
    }

    private fun checkBatches() {
        if (!PanEngine.alive || !PanEngine.tasksLoaded) return
        vm.tg.onTasks()
        var changed = false
        for (b in batches.toList()) {
            if (b.state != "active") continue
            val st = stats(b)
            if (st.total == 0) { batches.remove(b); changed = true; continue }      // 任务都被删了
            if (st.active > 0 || st.paused > 0) continue
            if (st.done == st.total) {
                b.state = "done"
                changed = true
                val what = when (b.provider) { "telegram" -> "Telegram"; "torrent" -> "BT "; else -> "网盘" }
                vm.toast("✓ ${what}下载完成：${b.title}")
                Notifier.panDone(app, b.title, st.files, b.saveDir, what)
                vm.cloud.batchFinished(b)
            } else if (st.failed > 0 && warned[b.id] != st.failed) {
                warned[b.id] = st.failed
                vm.toast("${b.title}：" + (if (st.total > 1) "${st.failed} 个文件下载失败" else "下载失败") + "，可以在「下载」页重试")
            }
        }
        if (changed) saveBatches()
    }

    private fun ids(b: PanBatch, vararg statuses: String) = b.tasks().filter { it.status in statuses }.map { it.id }

    fun pause(b: PanBatch) { PanEngine.call("pauseMany", JSONObject().put("ids", JSONArray(ids(b, "running", "queued")))) }

    fun resume(b: PanBatch) {
        PanEngine.call("resumeMany", JSONObject().put("ids", JSONArray(ids(b, "paused", "failed"))))
        DownloadService.start(app)
    }

    fun retryTask(t: PanTask) {
        PanEngine.call("resume", JSONObject().put("id", t.id))
        DownloadService.start(app)
    }

    /** 删除这一批任务；deleteFiles：连同已下载的文件一起删 */
    fun delete(b: PanBatch, deleteFiles: Boolean) {
        val paths = if (deleteFiles) b.tasks().mapNotNull { it.filePath.takeIf { p -> p.isNotEmpty() } } else emptyList()
        PanEngine.call("removeMany", JSONObject().put("ids", JSONArray(b.taskIds)).put("deleteFile", deleteFiles)) { _, _ ->
            // 文件删掉了：让相册 / 音乐 App 里也去掉（扫描一个已经不存在的文件 = 从系统媒体库里删掉这一条）
            if (paths.isNotEmpty()) {
                runCatching { android.media.MediaScannerConnection.scanFile(app, paths.toTypedArray(), null, null) }
                vm.tg.onFilesDeleted(paths)
            }
        }
        batches.remove(b)
        shares.forEach { it.batchIds.remove(b.id) }
        saveBatches()
    }

    /** 「清除已结束」：全部下完的批次从列表移除（文件保留） */
    fun clearFinished() = batches.filter { it.state == "done" }.forEach { delete(it, false) }

    val anyActive get() = PanEngine.activeCount > 0

    // ---------------------------------------------------------------- 账号 / 扫码登录
    fun refreshAccounts() {
        PanEngine.call("accounts") { r, _ ->
            val arr = r as? JSONArray ?: return@call
            accounts = List(arr.length()) { i ->
                arr.getJSONObject(i).let {
                    PanAccount(it.optString("provider"), it.optString("providerName"), it.optBoolean("loggedIn"),
                        it.optString("nickname"), it.optString("vip"), it.optString("note"), it.optLong("expiresAt"))
                }
            }
        }
    }

    fun startLogin(provider: String) {
        if (!PanEngine.alive) { vm.toast(PanEngine.error.ifEmpty { "网盘解析组件还没启动好，请稍后再试" }); return }
        val l = PanLogin(provider)
        login = l
        requestQr(l)
    }

    fun requestQr(l: PanLogin) {
        l.status = "正在获取二维码…"
        l.expired = false
        l.image = null
        PanEngine.call("startQR", JSONObject().put("provider", l.provider)) { r, e ->
            val o = r as? JSONObject
            if (e.isNotEmpty() || o == null) { l.status = "获取二维码失败：$e"; l.expired = true; return@call }
            l.qrId = o.optString("id")
            l.hint = o.optString("hint")
            val bytes = runCatching { android.util.Base64.decode(o.optString("image").substringAfter(","), android.util.Base64.DEFAULT) }.getOrNull()
            l.png = bytes
            l.image = bytes?.let { android.graphics.BitmapFactory.decodeByteArray(it, 0, it.size)?.asImageBitmap() }
            l.status = "等待扫码…"
        }
    }

    /** 查一次扫码结果（登录窗口每 2 秒调一次） */
    fun pollQr(l: PanLogin) {
        if (l.qrId.isEmpty() || l.expired || login !== l) return
        PanEngine.call("pollQR", JSONObject().put("provider", l.provider).put("qrId", l.qrId)) { r, e ->
            if (login !== l) return@call
            val o = r as? JSONObject
            if (e.isNotEmpty() || o == null) { l.status = "查询失败：$e"; return@call }
            when (o.optString("state")) {
                "waiting" -> l.status = "等待扫码…"
                "scanned" -> l.status = "已扫码，请在手机上确认登录"
                "expired" -> { l.status = "二维码已过期"; l.expired = true }
                "rejected" -> { l.status = "已在手机上取消"; l.expired = true }
                "confirmed" -> loggedIn(l.provider, o.optJSONObject("account"))
            }
        }
    }

    fun loginToken(provider: String, token: String) {
        PanEngine.call("loginToken", JSONObject().put("provider", provider).put("token", token.trim())) { r, e ->
            if (e.isNotEmpty()) vm.toast("登录失败：$e") else loggedIn(provider, r as? JSONObject)
        }
    }

    private fun loggedIn(provider: String, acc: JSONObject?) {
        login = null
        val who = acc?.optString("nickname").orEmpty()
        val vip = acc?.optString("vip").orEmpty()
        vm.toast("✓ 已登录${PAN_PROVIDERS[provider]}" + (if (who.isNotEmpty()) "：$who" else "") + (if (vip.isNotEmpty()) "（$vip）" else ""))
        refreshAccounts()
        shares.filter { it.provider == provider && it.state == "list" }.forEach { s ->
            PanEngine.call("downloadNote", JSONObject().put("sessionId", s.session)) { r, e ->
                if (e.isNotEmpty()) open(s) else s.note = (r as? String).orEmpty()
            }
        }
    }

    fun logout(provider: String) {
        PanEngine.call("logout", JSONObject().put("provider", provider)) { _, _ -> refreshAccounts() }
    }

    // ---------------------------------------------------------------- 验证码
    private fun fetchCaptcha() {
        if (captcha != null) return
        PanEngine.call("pendingCaptchas") { r, _ ->
            val arr = r as? JSONArray ?: return@call
            if (arr.length() > 0 && captcha == null) captcha = arr.getJSONObject(0)
        }
    }

    fun answerCaptcha(code: String?) {
        val c = captcha ?: return
        captcha = null
        if (code.isNullOrBlank()) PanEngine.call("cancelCaptcha", JSONObject().put("id", c.optString("id")))
        else PanEngine.call("submitCaptcha", JSONObject().put("id", c.optString("id")).put("code", code.trim()))
        fetchCaptcha()      // 可能还有下一个
    }

    // ---------------------------------------------------------------- 网盘下载设置
    fun setting(key: String): Int = PanEngine.settings.optInt(key)

    fun changeSetting(key: String, value: Int) {
        val st = JSONObject(PanEngine.settings.toString()).put(key, value)
        PanEngine.call("saveSettings", JSONObject().put("settings", st)) { r, e ->
            if (e.isNotEmpty()) vm.toast("保存失败：$e")
            refreshSettings()
        }
    }

    var settingsVersion by mutableStateOf(0)
        private set

    private fun refreshSettings() {
        PanEngine.call("getSettings") { r, _ ->
            (r as? JSONObject)?.let { PanEngine.updateSettings(it); settingsVersion++ }
        }
    }
}
