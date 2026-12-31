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

fun resolveSources() {
    output("version", target.version)
    for (rpm in target.components) {
        val url = "https://github.com/${rpm.repository}.git"
        val revision = head(url, target.osBranch)!!
        if (rpm.fork == null) {
            pins[key(rpm.name)] = revision
        } else {
            output(rpm.name, "$url ${target.osBranch} $revision ${rpm.fork}")
            pins["${key(rpm.name)}_UPSTREAM"] = revision
        }
    }
    for ((pkg, url) in target.sig) {
        val exact = if (pkg == "conmon-rs") {
            if (target.el == "10") "cloud10s-okd-${target.version}-el10s" else null
        } else "${target.stream}-sig-cloud-okd-${target.version}"
        val direct = exact?.let { head(url, it, optional = true) }
        val revision = direct ?: if (pkg == "conmon-rs") {
            head(url, "${target.stream}-sig-cloud")!!
        } else {
            check(target.el == "9") { "No source for $pkg on ${target.key}" }
            val base = "c10s-sig-cloud-okd-${target.version}"
            val upstream = head(url, base)!!
            output(pkg, "$url $base $upstream rpms/$pkg-el9-${target.version}")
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
    val facts = command("bash", "scripts/discover.sh", target.version)!!.lines()
        .associate { it.substringBefore('=') to it.substringAfter('=') }
    val route = if (mode == "kola") "kola" else strategy(target, facts.getValue("NODE_STREAM"))
    pins["STRATEGY"] = route
    if (route == "skip") return
    for (name in listOf("PAYLOAD", "RELEASE_TAG", "RELEASE_SHA", "UPSTREAM")) pins[name] = facts.getValue(name)
    val os = "https://github.com/openshift/os.git"
    val revision = head(os, target.osBranch)!!
    pins["KOLA_SHA"] = revision
    if (mode == "kola") {
        pins["TEST_NODE"] = image(System.getenv("TEST_NODE"))
        return
    }
    pins["CENTOS"] = centosImage()
    if (route == "compose") {
        output("os", "$os ${target.osBranch} $revision okd/os-${target.version}")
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
// One line of inert, whitespace-separated assignments. Never source this data.
output("pins", pins.entries.joinToString(" ") { (name, value) ->
    require((name == "UPSTREAM" && value.isEmpty()) || value.matches(Regex("[A-Za-z0-9@./:_+-]+"))) { "Invalid $name" }
    "$name=$value"
})
