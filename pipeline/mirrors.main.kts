#!/usr/bin/env kotlinr
@file:Import("targets.kts")

import java.io.File
import java.nio.file.Files

data class CommandResult(val status: Int, val output: String, val error: String)

fun commandDetails(result: CommandResult): String = listOf(result.output, result.error)
    .filter { it.isNotEmpty() }
    .joinToString("\n")
    .let { if (it.isEmpty()) "" else "\n$it" }

fun runCommand(vararg args: String, cwd: File? = null): CommandResult {
    val processBuilder = ProcessBuilder(*args)
    if (cwd != null) processBuilder.directory(cwd)
    processBuilder.redirectErrorStream(false)
    val process = processBuilder.start()
    var error = ""
    val stderr = Thread { error = process.errorStream.bufferedReader().readText().trimEnd() }
    stderr.start()
    val output = process.inputStream.bufferedReader().readText().trimEnd()
    val status = process.waitFor()
    stderr.join()
    if (status == 0 && error.isNotEmpty()) System.err.println(error)
    return CommandResult(status, output, error)
}

fun fail(message: String): Nothing {
    System.err.println(message)
    kotlin.system.exitProcess(1)
}

fun checkCommand(vararg args: String, cwd: File? = null) {
    val result = runCommand(*args, cwd = cwd)
    if (result.status != 0) {
        fail("Command failed (${result.status}): ${args.joinToString(" ")}${commandDetails(result)}")
    }
}

fun printSource(source: MirrorSource) {
    val optional = if (source.optional) "optional" else "required"
    println(listOf(source.url, source.branch, source.ref, optional).joinToString("\t"))
}

val mirrorUrl = System.getenv("MIRROR_URL")?.takeIf { it.isNotBlank() } ?: MIRROR_URL

if (args.firstOrNull() == "--list") {
    mirrorSources.forEach { printSource(it) }
    kotlin.system.exitProcess(0)
}

val coreosUrl = System.getenv("COREOS_URL")?.takeIf { it.isNotBlank() }
    ?: fail("COREOS_URL is required")
val coreosBranch = System.getenv("COREOS_BRANCH")?.takeIf { it.isNotBlank() }
    ?: fail("COREOS_BRANCH is required")
val sources = listOf(MirrorSource(coreosUrl, coreosBranch)) + mirrorSources

val auth = runCommand("gh", "auth", "setup-git")
if (auth.status != 0) fail("gh auth setup-git failed (${auth.status})${commandDetails(auth)}")

val work = Files.createTempDirectory("okd-mirror-").toFile()
try {
    checkCommand("git", "init", "-q", "--bare", work.absolutePath)
    sources.forEachIndexed { index, source ->
        val upstreamRef = "refs/heads/${source.branch}"
        val upstream = runCommand("git", "ls-remote", "--exit-code", "--heads", source.url, upstreamRef)
        if (upstream.status == 2) {
            if (!source.optional) fail("Missing required upstream branch: ${source.url} ${source.branch}")
            println("Skipping missing optional branch: ${source.url} ${source.branch}")
            val mirrorRef = "refs/heads/${source.ref}"
            val existing = runCommand("git", "ls-remote", "--exit-code", mirrorUrl, mirrorRef)
            when (existing.status) {
                0 -> checkCommand("git", "push", "--delete", mirrorUrl, mirrorRef, cwd = work)
                2 -> {}
                else -> fail("Failed to query mirror: ${source.ref} (${existing.status})${commandDetails(existing)}")
            }
            return@forEachIndexed
        }
        if (upstream.status != 0) {
            fail("Failed to query upstream: ${source.url} ${source.branch} (${upstream.status})${commandDetails(upstream)}")
        }
        val sha = upstream.output.lineSequence().firstOrNull()?.substringBefore('\t')
            ?: fail("No commit returned for ${source.url} ${source.branch}")
        val mirrorRef = "refs/heads/${source.ref}"
        val existing = runCommand("git", "ls-remote", "--exit-code", mirrorUrl, mirrorRef)
        val old = when (existing.status) {
            0 -> existing.output.lineSequence().firstOrNull()?.substringBefore('\t')
                ?: fail("No mirror commit returned for ${source.ref}")
            2 -> null
            else -> fail("Failed to query mirror: ${source.ref} (${existing.status})${commandDetails(existing)}")
        }
        if (old == sha) {
            println("Up to date: ${source.ref} $sha")
            return@forEachIndexed
        }
        checkCommand("git", "fetch", "--no-tags", "--force", source.url,
            "$upstreamRef:refs/mirror/$index", cwd = work)
        val fetchedRef = "refs/mirror/$index"
        val fetched = runCommand("git", "rev-parse", "--verify", fetchedRef, cwd = work)
        if (fetched.status != 0) {
            fail("Failed to read fetched commit for ${source.ref} (${fetched.status})${commandDetails(fetched)}")
        }
        val tip = fetched.output.lineSequence().firstOrNull()?.trim()
            ?: fail("No fetched commit returned for ${source.ref}")
        if (tip != sha) {
            fail("Fetched tip mismatch for ${source.ref}: expected $sha, got $tip")
        }
        if (old == null) {
            checkCommand("git", "push", mirrorUrl, "$sha:$mirrorRef", cwd = work)
        } else {
            checkCommand("git", "push", "--force-with-lease=$mirrorRef:$old", mirrorUrl,
                "$sha:$mirrorRef", cwd = work)
        }
        println("Updated: ${source.ref} ${old ?: "(new)"} -> $sha")
    }

} finally {
    work.deleteRecursively()
}
