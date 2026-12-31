#!/usr/bin/env kotlinr
@file:Import("targets.kts")

import java.io.File

fun command(vararg args: String, missing: Boolean = false): String? {
    val process = ProcessBuilder(*args).redirectError(ProcessBuilder.Redirect.INHERIT).start()
    val result = process.inputStream.bufferedReader().readText().trim()
    val status = process.waitFor()
    if (missing && status == 2) return null
    check(status == 0) { "Failed: ${args.joinToString(" ")}" }
    return result
}

fun head(url: String, branch: String, optional: Boolean = false) =
    command("git", "ls-remote", "--exit-code", "--heads", url, "refs/heads/$branch",
            missing = optional)?.let { sha(it.substringBefore('\t')) }

fun forkRule(target: String) = forkRules[target] ?: error("Unknown fork target: $target")

val target = targets.getValue(args.single())
val pins = linkedMapOf<String, String>()
fun centosImage(): String {
    val repo = "quay.io/centos/centos"
    val digest = command("skopeo", "inspect", "--no-tags", "--format", "{{.Digest}}",
                         "docker://$repo:stream${target.el}")!!
    return image("$repo@$digest")
}
fun output(name: String, value: String) {
    require(value.none { it == '\n' || it == '\r' })
    val line = "$name=$value"
    System.getenv("GITHUB_OUTPUT")?.let { File(it).appendText("$line\n") } ?: println(line)
}

data class SyncRequest(val name: String, val lock: String, val request: String, val rule: ForkRule)
val syncRequests = mutableListOf<SyncRequest>()

fun syncName(name: String) = when (name) {
    "crio-credential-provider" -> "provider"
    "cri-o" -> "crio"
    "cri-tools" -> "tools"
    else -> name
}

fun addSync(component: String, request: String, rule: ForkRule) {
    val name = syncName(component)
    val lock = when (name) {
        "os" -> "os-${target.key}"
        "oc" -> "oc-${target.version}"
        "provider" -> "crio-credential-provider-${target.version}"
        "crio" -> "crio-${target.key}"
        "tools" -> "tools-${target.key}"
        else -> error("Unknown sync component: $name")
    }
    require(syncRequests.none { it.name == name }) { "Duplicate sync component: $name" }
    syncRequests += SyncRequest(name, lock, request, rule)
}

fun syncsJson(): String = buildString {
    append("{\"include\":[")
    syncRequests.forEachIndexed { index, sync ->
        if (index > 0) append(",")
        append("{\"name\":").append(json(sync.name))
        append(",\"result\":").append(json("${target.key}-${sync.name}"))
        append(",\"lock\":").append(json(sync.lock))
        append(",\"request\":").append(json(sync.request))
        append(",\"rule\":").append(json(sync.rule.toJson()))
        append("}")
    }
    append("]}")
}

fun resolveSources() {
    output("version", target.version)
    for (rpm in target.components) {
        val rule = rpm.fork?.let { forkRule(it) }
        val url = rule?.url ?: MIRROR_URL
        val branch = rule?.branch ?: mirrorRef(githubUrl(rpm.repository), target.osBranch)
        val revision = head(url, branch)!!
        if (rule == null) {
            pins[key(rpm.name)] = revision
        } else {
            addSync(rpm.name, "${rule.upstreamUrl} ${rule.upstreamBranch} $revision ${rpm.fork}", rule)
            pins["${key(rpm.name)}_UPSTREAM"] = revision
        }
    }
    for ((pkg, url) in target.sig) {
        val source = sigSourcesByName.getValue(pkg)
        require(source.url == url) { "Source URL mismatch for $pkg" }
        val exact = source.exact[target.el]?.let { expandBranch(it, target.version) }
        val direct = exact?.let { head(MIRROR_URL, mirrorRef(source.url, it), optional = true) }
        val shared = source.shared[target.el]
        val fallback = source.fallback[target.el]?.let { expandBranch(it, target.version) }
        val revision = direct ?: if (shared != null) {
            head(MIRROR_URL, mirrorRef(source.url, shared))!!
        } else {
            check(target.el == "9") { "No source for $pkg on ${target.key}" }
            val base = fallback ?: error("No fallback branch for $pkg on ${target.key}")
            val forkTarget = sigFork(pkg, target.version)
            val rule = forkRule(forkTarget)
            require(rule.upstreamBranch == base) { "Fork branch mismatch for $pkg" }
            val upstream = head(rule.url, rule.branch)!!
            addSync(pkg, "$url $base $upstream $forkTarget", rule)
            pins["${key(pkg)}_UPSTREAM"] = upstream
            continue
        }
        pins[key(pkg)] = revision
    }
}

fun resolve() {
    val mode = System.getenv("BUILD_MODE") ?: "release"
    if (mode == "rpms") {
        pins["STRATEGY"] = "rpms"
        pins["CENTOS"] = centosImage()
        resolveSources()
        return
    }
    val facts = command("python3", "scripts/discover.py", target.version)!!.lines()
        .associate { it.substringBefore('=') to it.substringAfter('=') }
    val route = if (mode == "kola") "kola" else strategy(target, facts.getValue("NODE_STREAM"))
    pins["STRATEGY"] = route
    if (route == "skip") return
    for (name in listOf("PAYLOAD", "RELEASE_TAG", "RELEASE_SHA", "UPSTREAM")) pins[name] = facts.getValue(name)
    val osRule = forkRule(osFork(target.version))
    val revision = head(osRule.url, osRule.branch)!!
    pins["KOLA_SHA"] = revision
    if (mode == "kola") {
        pins["TEST_NODE"] = image(System.getenv("TEST_NODE"))
        return
    }
    pins["CENTOS"] = centosImage()
    if (route == "compose") {
        addSync("os", "${osRule.upstreamUrl} ${osRule.upstreamBranch} $revision ${osRule.target}", osRule)
        resolveSources()
    }
    val toolkit = facts["TOOLKIT"]
    if (!toolkit.isNullOrBlank() && (facts["DTK_STREAM"] == target.stream ||
        (route == "reuse" && facts["DTK_STREAM"].isNullOrBlank()))) pins["TOOLKIT"] = image(toolkit)
    if (route == "reuse" || !target.preserveKernel) {
        pins["KERNEL"] = command("bash", "scripts/kernel.sh", pins.getValue("CENTOS"))!!
    }
}

resolve()
output("strategy", pins.getValue("STRATEGY"))
output("syncs", syncsJson())
// One line of inert, whitespace-separated assignments. Never source this data.
output("pins", pins.entries.joinToString(" ") { (name, value) ->
    require((name == "UPSTREAM" && value.isEmpty()) || value.matches(Regex("[A-Za-z0-9@./:_+-]+"))) { "Invalid $name" }
    "$name=$value"
})
