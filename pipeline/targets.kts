import java.net.URI

val MIRROR_REPO = "Gentoli/okd-os-mirrors"
val MIRROR_URL = "https://github.com/$MIRROR_REPO.git"

fun mirrorRef(url: String, branch: String): String {
    val path = URI(url).path.removePrefix("/").removeSuffix(".git")
    return "upstream/$path/$branch"
}

fun expandBranch(pattern: String, version: String) = pattern.replace("{okd_version}", version)

// Use the spec from the same release commit as the source it packages.
enum class Builder(val artifacts: String) {
    KUBERNETES("source/_output/local/releases/rpms/*.rpm"),
    OC("source/_output/rpms/**/*.rpm"),
    PROVIDER("rpmbuild/RPMS/**/*.rpm"),
    SIG("rpmbuild/RPMS/**/*.rpm")
}

data class Rpm(val name: String, val repository: String, val spec: String, val builder: Builder,
               val fork: String? = null)

data class ForkRule(val target: String, val kind: String, val upstreamUrl: String, val upstreamBranch: String,
                    val paths: List<String>, val references: Map<String, String> = emptyMap()) {
    val url = MIRROR_URL
    val branch = mirrorRef(upstreamUrl, upstreamBranch)
    fun toJson(): String = buildString {
        append("{\"target\":").append(json(target))
        append(",\"kind\":").append(json(kind))
        append(",\"url\":").append(json(url))
        append(",\"branch\":").append(json(branch))
        append(",\"upstreamUrl\":").append(json(upstreamUrl))
        append(",\"upstreamBranch\":").append(json(upstreamBranch))
        append(",\"paths\":[").append(paths.joinToString(",") { json(it) }).append("]")
        append(",\"references\":{")
        append(references.entries.joinToString(",") { "${json(it.key)}:${json(it.value)}" })
        append("}}")
    }
}

data class SigSource(val project: String, val url: String,
                     val exact: Map<String, String>, val shared: Map<String, String> = emptyMap(),
                     val fallback: Map<String, String> = emptyMap())

data class MirrorSource(val url: String, val branch: String, val optional: Boolean = false) {
    val ref = mirrorRef(url, branch)
}

fun json(value: String) = "\"" + value.replace("\\", "\\\\").replace("\"", "\\\"") + "\""
fun githubUrl(repository: String) = "https://github.com/$repository.git"
fun osFork(version: String) = "okd/os-$version"
fun ocFork(version: String) = "rpms/oc-$version"
fun providerFork(version: String) = "rpms/crio-credential-provider-$version"
fun sigFork(project: String, version: String) = "rpms/$project-el9-$version"

fun provider(name: String, project: String, fork: String? = null) =
    Rpm(name, "openshift/$project", "$name.spec", Builder.PROVIDER, fork)

val sigSources = listOf(
    SigSource(
        "cri-o", "https://gitlab.com/CentOS/cloud/rpms/cri-o.git",
        exact = mapOf("9" to "c9s-sig-cloud-okd-{okd_version}", "10" to "c10s-sig-cloud-okd-{okd_version}"),
        fallback = mapOf("9" to "c10s-sig-cloud-okd-{okd_version}"),
    ),
    SigSource(
        "cri-tools", "https://gitlab.com/CentOS/cloud/rpms/cri-tools.git",
        exact = mapOf("9" to "c9s-sig-cloud-okd-{okd_version}", "10" to "c10s-sig-cloud-okd-{okd_version}"),
        fallback = mapOf("9" to "c10s-sig-cloud-okd-{okd_version}"),
    ),
    SigSource(
        "conmon-rs", "https://gitlab.com/CentOS/cloud/rpms/conmon-rs.git",
        exact = mapOf("10" to "cloud10s-okd-{okd_version}-el10s"),
        shared = mapOf("9" to "c9s-sig-cloud", "10" to "c10s-sig-cloud"),
    ),
)
val sigSourcesByName = sigSources.associateBy { it.project }
val sigReferenceBranches = mapOf(
    "c9s" to "c9s-sig-cloud-okd-4.20",
    "c10s" to "c10s-sig-cloud-okd-4.20",
)

data class Target(val key: String, val repoVersion: String) {
    val version = key.substringBefore('-')
    val stream = key.substringAfter('-')
    val el = stream.removePrefix("c").removeSuffix("s")
    val osBranch = "release-$version"
    val canCompose = stream == "c9s"
    val preserveKernel = version == "4.20" && canCompose
    val components = buildList {
        add(Rpm("kubernetes", "openshift/kubernetes", "openshift.spec", Builder.KUBERNETES))
        add(Rpm("oc", "openshift/oc", "oc.spec", Builder.OC, ocFork(version)))
        add(provider("ecr-credential-provider", "cloud-provider-aws"))
        add(provider("acr-credential-provider", "cloud-provider-azure"))
        add(provider("gcr-credential-provider", "cloud-provider-gcp"))
        if (version == "4.22") add(provider("crio-credential-provider", "crio-credential-provider",
                                           providerFork(version)))
    }
    val sig = sigSources.map { Rpm(it.project, it.url, "SPECS/${it.project}.spec", Builder.SIG) }
    val providers = components.filter { it.builder == Builder.PROVIDER }.map { it.name }
}

val targets = listOf(Target("4.20-c9s", "9.6"), Target("4.22-c9s", "9.8"),
                     Target("4.22-c10s", "10.0")).associateBy { it.key }
val versions = targets.values.map { it.version }.distinct()
val forkRules: Map<String, ForkRule> = buildMap {
    fun add(rule: ForkRule) {
        require(put(rule.target, rule) == null) { "Duplicate fork target: ${rule.target}" }
    }
    for (version in versions) {
        add(ForkRule(osFork(version), "os", "https://github.com/openshift/os.git", "release-$version",
            listOf("build-node-image.sh", "c9s.repo", "extensions/centos-9.yaml", "packages-openshift.yaml")))
        add(ForkRule(ocFork(version), "openshift-rpm", "https://github.com/openshift/oc.git",
            "release-$version", listOf("oc.spec")))
        if (version == "4.22") add(ForkRule(providerFork(version), "openshift-rpm",
            "https://github.com/openshift/crio-credential-provider.git", "release-$version",
            listOf("crio-credential-provider.spec")))
        for (source in sigSources.filter { it.fallback.containsKey("9") }) {
            add(ForkRule(sigFork(source.project, version), "sig-rpm", source.url,
                "c10s-sig-cloud-okd-$version", listOf("SPECS/${source.project}.spec", "SOURCES/*"),
                sigReferenceBranches.mapValues { mirrorRef(source.url, it.value) }))
        }
    }
}

val mirrorSources: List<MirrorSource> = (
    forkRules.values.map { MirrorSource(it.upstreamUrl, it.upstreamBranch) } +
    targets.values.flatMap { target ->
        target.components.filter { it.fork == null }
            .map { MirrorSource(githubUrl(it.repository), target.osBranch) } +
        sigSources.flatMap { source ->
            listOfNotNull(
                source.exact[target.el]?.let {
                    MirrorSource(source.url, expandBranch(it, target.version), optional = true)
                },
                source.shared[target.el]?.let { MirrorSource(source.url, it) },
                source.fallback[target.el]?.let {
                    MirrorSource(source.url, expandBranch(it, target.version))
                },
            )
        }
    } +
    sigSources.filter { it.fallback.containsKey("9") }.flatMap { source ->
        sigReferenceBranches.values.map { MirrorSource(source.url, it, optional = true) }
    }
).groupBy { it.url to it.branch }
    .map { (key, duplicates) -> MirrorSource(key.first, key.second, duplicates.all { it.optional }) }

fun key(name: String) = name.replace('-', '_').uppercase()
fun sha(value: String) = value.also { require(it.matches(Regex("[a-f0-9]{40}"))) { "Invalid git commit: $it" } }
fun image(value: String) = value.also {
    require(it.matches(Regex("[a-z0-9.-]+/[a-z0-9._/-]+@sha256:[0-9a-f]{64}"))) { "Expected digest: $it" }
}
fun strategy(target: Target, stream: String?) = when {
    stream == target.stream -> "reuse"
    target.canCompose -> "compose"
    else -> "skip"
}
