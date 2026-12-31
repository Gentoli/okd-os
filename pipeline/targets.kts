// The supported release lines and package recipes are ordinary Kotlin source.
data class Target(val key: String, val repoVersion: String) {
    val version = key.substringBefore('-')
    val stream = key.substringAfter('-')
    val el = stream.removePrefix("c").removeSuffix("s")
    val osBranch = "release-$version"
    val canCompose = stream == "c9s"
    val preserveKernel = version == "4.20" && canCompose
    val components = buildMap {
        put("kubernetes", "openshift/kubernetes")
        put("oc", "openshift/oc")
        put("ecr-credential-provider", "openshift/cloud-provider-aws")
        put("acr-credential-provider", "openshift/cloud-provider-azure")
        put("gcr-credential-provider", "openshift/cloud-provider-gcp")
        if (version == "4.22") put("crio-credential-provider", "openshift/crio-credential-provider")
    }
    val sig = listOf("cri-o", "cri-tools", "conmon-rs")
    val providers = components.keys.filter { it.endsWith("-credential-provider") }
}

val targets = listOf(Target("4.20-c9s", "9.6"), Target("4.22-c9s", "9.8"),
                     Target("4.22-c10s", "10.0")).associateBy { it.key }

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
