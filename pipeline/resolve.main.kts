#!/usr/bin/env kotlinr
@file:Repository("https://repo.maven.apache.org/maven2/")
@file:DependsOn("org.jetbrains.kotlinx:kotlinx-serialization-json-jvm:1.11.0")
@file:Import("targets.kts")
@file:Import("plan-json.kts")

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

fun resolveComponent(rpm: Rpm): Source {
    val rule = rpm.fork?.let { forkRule(it) }
    val url = rule?.url ?: MIRROR_URL
    val branch = rule?.branch ?: mirrorRef(githubUrl(rpm.repository), target.osBranch)
    return Source(head(url, branch)!!, rule?.target)
}

fun resolveSig(pkg: String, url: String): Source {
    val source = sigSourcesByName.getValue(pkg)
    require(source.url == url) { "Source URL mismatch for $pkg" }
    val exact = source.exact[target.el]?.let { expandBranch(it, target.version) }
    val direct = exact?.let { head(MIRROR_URL, mirrorRef(source.url, it), optional = true) }
    val shared = source.shared[target.el]
    val fallback = source.fallback[target.el]?.let { expandBranch(it, target.version) }
    val revision = direct ?: shared?.let { head(MIRROR_URL, mirrorRef(source.url, it))!! }
    if (revision != null) return Source(revision)
    check(target.el == "9") { "No source for $pkg on ${target.key}" }
    val base = fallback ?: error("No fallback branch for $pkg on ${target.key}")
    val forkTarget = sigFork(pkg, target.version)
    val rule = forkRule(forkTarget)
    require(rule.upstreamBranch == base) { "Fork branch mismatch for $pkg" }
    return Source(head(rule.url, rule.branch)!!, rule.target)
}

fun resolveOs(maintained: Boolean): Source {
    val rule = forkRule(osFork(target.version))
    val revision = head(rule.url, rule.branch)!!
    return Source(revision, if (maintained) rule.target else null)
}

fun resolve(): Map<String, Source> = buildMap {
    fun add(name: String, source: Source) {
        require(put(name, source) == null) { "Duplicate source component: $name" }
    }
    fun addPackages() {
        for (rpm in target.components) add(rpm.name, resolveComponent(rpm))
        for (rpm in target.sig) add(rpm.name, resolveSig(rpm.name, rpm.repository))
    }
    val mode = System.getenv("BUILD_MODE") ?: "release"
    if (mode == "rpms") {
        pins["STRATEGY"] = "rpms"
        pins["CENTOS"] = centosImage()
        addPackages()
        return@buildMap
    }
    val facts = command("python3", "scripts/discover.py", target.version)!!.lines()
        .associate { it.substringBefore('=') to it.substringAfter('=') }
    val route = if (mode == "kola") "kola" else strategy(target, facts.getValue("NODE_STREAM"))
    pins["STRATEGY"] = route
    if (route == "skip") return@buildMap
    for (name in listOf("PAYLOAD", "RELEASE_TAG", "RELEASE_SHA", "UPSTREAM")) pins[name] = facts.getValue(name)
    if (mode == "kola") {
        add("os", resolveOs(maintained = false))
        pins["TEST_NODE"] = image(System.getenv("TEST_NODE"))
        return@buildMap
    }
    pins["CENTOS"] = centosImage()
    add("os", resolveOs(maintained = route == "compose"))
    if (route == "compose") addPackages()
    val toolkit = facts["TOOLKIT"]
    if (!toolkit.isNullOrBlank() && (facts["DTK_STREAM"] == target.stream ||
        (route == "reuse" && facts["DTK_STREAM"].isNullOrBlank()))) pins["TOOLKIT"] = image(toolkit)
    if (route == "reuse" || !target.preserveKernel) {
        pins["KERNEL"] = command("just", "kernel", "latest", pins.getValue("CENTOS"))!!
    }
}

val planning = resolve()
val syncs = planning.mapNotNull { (name, source) ->
    source.fork?.let { fork ->
        val rule = forkRules.getValue(fork)
        SyncRequest(
            name,
            "${rule.upstreamUrl} ${rule.upstreamBranch} ${source.base} ${rule.target}",
            rule
        )
    }
}
val syncResults = syncs.map { syncResultName(target.key, it.name) }
require(syncResults.distinct().size == syncResults.size) { "Duplicate sync result" }
output("strategy", pins.getValue("STRATEGY"))
output("syncs", syncsJson(target.key, syncs))
output("has_syncs", syncs.isNotEmpty().toString())
output("sources", sourcesJson(planning))
output("pins", pinsJson(pins))
