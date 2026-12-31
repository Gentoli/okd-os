// Use the spec from the same release commit as the source it packages.
enum class Builder(val artifacts: String) {
    KUBERNETES("source/_output/local/releases/rpms/*.rpm"),
    OC("source/_output/rpms/**/*.rpm"),
    PROVIDER("rpmbuild/RPMS/**/*.rpm"),
    SIG("rpmbuild/RPMS/**/*.rpm")
}

data class Rpm(val name: String, val repository: String, val spec: String, val builder: Builder,
               val fork: String? = null)

fun provider(name: String, project: String, fork: String? = null) =
    Rpm(name, "openshift/$project", "$name.spec", Builder.PROVIDER, fork)

// OpenShift tracks these as external packages. Use the OKD Cloud SIG dist-git specs.
fun external(name: String) = Rpm(name, "https://gitlab.com/CentOS/cloud/rpms/$name.git",
                               "SPECS/$name.spec", Builder.SIG)

data class Target(val key: String, val repoVersion: String) {
    val version = key.substringBefore('-')
    val stream = key.substringAfter('-')
    val el = stream.removePrefix("c").removeSuffix("s")
    val osBranch = "release-$version"
    val canCompose = stream == "c9s"
    val preserveKernel = version == "4.20" && canCompose
    val components = buildList {
        add(Rpm("kubernetes", "openshift/kubernetes", "openshift.spec", Builder.KUBERNETES))
        add(Rpm("oc", "openshift/oc", "oc.spec", Builder.OC, "rpms/oc-$version"))
        add(provider("ecr-credential-provider", "cloud-provider-aws"))
        add(provider("acr-credential-provider", "cloud-provider-azure"))
        add(provider("gcr-credential-provider", "cloud-provider-gcp"))
        if (version == "4.22") add(provider("crio-credential-provider", "crio-credential-provider",
                                           "rpms/crio-credential-provider-$version"))
    }
    val sig = listOf("cri-o", "cri-tools", "conmon-rs").map { external(it) }
    val providers = components.filter { it.builder == Builder.PROVIDER }.map { it.name }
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
