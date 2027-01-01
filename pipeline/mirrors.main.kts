#!/usr/bin/env kotlinr
@file:Import("targets.kts")

import java.io.File
import java.nio.file.Files

data class CommandResult(val status: Int, val output: String)

fun runCommand(vararg args: String, cwd: File? = null): CommandResult {
    val processBuilder = ProcessBuilder(*args)
    if (cwd != null) processBuilder.directory(cwd)
    processBuilder.redirectErrorStream(true)
    val process = processBuilder.start()
    val output = process.inputStream.bufferedReader().readText().trimEnd()
    return CommandResult(process.waitFor(), output)
}

fun fail(message: String): Nothing {
    System.err.println(message)
    kotlin.system.exitProcess(1)
}

fun checkCommand(vararg args: String, cwd: File? = null) {
    val result = runCommand(*args, cwd = cwd)
    if (result.status != 0) {
        fail("Command failed (${result.status}): ${args.joinToString(" ")}\n${result.output}")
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
if (auth.status != 0) fail("gh auth setup-git failed (${auth.status})\n${auth.output}")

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
                else -> fail("Failed to query mirror: ${source.ref} (${existing.status})\n${existing.output}")
            }
            return@forEachIndexed
        }
        if (upstream.status != 0) {
            fail("Failed to query upstream: ${source.url} ${source.branch} (${upstream.status})\n${upstream.output}")
        }
        val sha = upstream.output.lineSequence().firstOrNull()?.substringBefore('\t')
            ?: fail("No commit returned for ${source.url} ${source.branch}")
        checkCommand("git", "fetch", "--no-tags", "--force", source.url,
            "$upstreamRef:refs/mirror/$index", cwd = work)
        val mirrorRef = "refs/heads/${source.ref}"
        val existing = runCommand("git", "ls-remote", "--exit-code", mirrorUrl, mirrorRef)
        val old = when (existing.status) {
            0 -> existing.output.lineSequence().firstOrNull()?.substringBefore('\t')
                ?: fail("No mirror commit returned for ${source.ref}")
            2 -> null
            else -> fail("Failed to query mirror: ${source.ref} (${existing.status})\n${existing.output}")
        }
        if (old == sha) {
            println("Up to date: ${source.ref} $sha")
            return@forEachIndexed
        }
        if (old == null) {
            checkCommand("git", "push", mirrorUrl, "$sha:$mirrorRef", cwd = work)
        } else {
            checkCommand("git", "push", "--force-with-lease=$mirrorRef:$old", mirrorUrl,
                "$sha:$mirrorRef", cwd = work)
        }
        println("Updated: ${source.ref} ${old ?: "(new)"} -> $sha")
    }

    val legacyUrl = System.getenv("LEGACY_REPO_URL")?.takeIf { it.isNotBlank() }
    if (legacyUrl != null) {
        fun remoteRefs(url: String, vararg patterns: String): List<Pair<String, String>> {
            val result = runCommand("git", "ls-remote", url, *patterns)
            if (result.status != 0) fail("Failed to query $url: ${result.output}")
            return result.output.lineSequence()
                .filter { it.isNotBlank() }
                .map { line ->
                    val parts = line.split('\t', limit = 2)
                    parts[0] to parts[1]
                }
                .toList()
        }
        fun mirrorOld(ref: String): String? {
            val result = runCommand("git", "ls-remote", "--exit-code", mirrorUrl, ref)
            return when (result.status) {
                0 -> result.output.lineSequence().firstOrNull()?.substringBefore('\t')
                    ?: fail("No mirror commit returned for $ref")
                2 -> null
                else -> fail("Failed to query mirror: $ref (${result.status})\n${result.output}")
            }
        }

        val legacyBranches = remoteRefs(
            legacyUrl, "refs/heads/coreos/*", "refs/heads/okd/*", "refs/heads/rpms/*"
        )
        legacyBranches.forEachIndexed { index, (sha, ref) ->
            val branch = ref.removePrefix("refs/heads/")
            checkCommand("git", "fetch", "--no-tags", "--force", legacyUrl,
                "+$ref:refs/legacy/$index", cwd = work)
            val old = mirrorOld(ref)
            if (old == null) {
                checkCommand("git", "push", mirrorUrl, "$sha:$ref", cwd = work)
            } else if (old != sha) {
                checkCommand("git", "push", "--force-with-lease=$ref:$old", mirrorUrl,
                    "$sha:$ref", cwd = work)
            }
            println("Migrated fork branch: $branch $sha")
            checkCommand("git", "push", legacyUrl, "--delete", ref, cwd = work)
        }
        val legacyTags = remoteRefs(legacyUrl, "refs/tags/source/*")
        if (legacyTags.isNotEmpty()) {
            checkCommand("git", "fetch", "--no-tags", "--force", legacyUrl,
                "+refs/tags/source/*:refs/tags/source/*", cwd = work)
        }
        legacyTags.forEach { (sha, ref) ->
            val old = mirrorOld(ref)
            if (old == null) {
                checkCommand("git", "push", mirrorUrl, "$ref:$ref", cwd = work)
            } else if (old != sha) {
                fail("Mirror source tag differs: $ref mirror=$old legacy=$sha")
            }
            println("Migrated source tag: $ref $sha")
            checkCommand("git", "push", legacyUrl, "--delete", ref, cwd = work)
        }
    }
} finally {
    work.deleteRecursively()
}
