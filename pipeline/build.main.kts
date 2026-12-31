#!/usr/bin/env kotlinr
@file:Repository("https://repo.maven.apache.org/maven2/")
@file:DependsOn("io.github.typesafegithub:github-workflows-kt:4.0.0")
@file:Import("targets.kts")

import io.github.typesafegithub.workflows.domain.*
import io.github.typesafegithub.workflows.domain.actions.*
import io.github.typesafegithub.workflows.domain.triggers.WorkflowDispatch
import io.github.typesafegithub.workflows.dsl.*
import io.github.typesafegithub.workflows.yaml.ConsistencyCheckJobConfig
import java.nio.file.Path

// All strategy decisions happen at render time. Inputs are inert job outputs.
val target = targets.getValue(args.single())
fun required(name: String) = System.getenv(name)?.takeIf { it.isNotBlank() } ?: error("Missing $name")
val pins = required("PINS").split(" ").associate { pair ->
    val (name, value) = pair.split("=", limit = 2)
    require(name.matches(Regex("[A-Z0-9_]+")) && value.matches(Regex("[a-zA-Z0-9_./:@+-]*")))
    name to value
}
val route = pins.getValue("STRATEGY")
require(route in listOf("compose", "reuse", "rpms", "kola"))
require(route != "compose" || target.canCompose)
val needsImages = route != "rpms"
val owner = required("GITHUB_REPOSITORY").lowercase()
require(owner.matches(Regex("[a-z0-9_.-]+/[a-z0-9_.-]+")))
val source = sha(required("GITHUB_SHA"))
val registry = "ghcr.io/${owner.substringBefore('/')}"
val plan = buildMap {
    put("TARGET", target.key)
    put("OKD_VERSION", target.version)
    put("STREAM", target.stream)
    put("EL", target.el)
    put("REPO_VERSION", target.repoVersion)
    put("MAIN_SHA", source)
    put("STRATEGY", route)
    put("REGISTRY", registry)
    if (route != "kola") put("CENTOS", image(pins.getValue("CENTOS")))
    if (needsImages) {
        put("PAYLOAD", image(pins.getValue("PAYLOAD")))
        put("RELEASE_TAG", pins.getValue("RELEASE_TAG"))
        put("RELEASE_SHA", sha(pins.getValue("RELEASE_SHA")))
        put("KOLA_SHA", sha(pins.getValue("KOLA_SHA")))
        put("VM", image(required("VM")))
        put("COSA", image(required("COSA")))
        val upstream = pins.getValue("UPSTREAM")
        if (upstream.isNotEmpty()) put("UPSTREAM", image(upstream))
        if (route == "reuse") image(upstream)
        pins["TOOLKIT"]?.let { put("TOOLKIT", image(it)) }
        if (route == "compose") {
            put("BASE", image(required("BASE")))
            put("OS_SHA", sha(required("OS_SHA")))
        }
        if (route == "reuse" || (route == "compose" && !target.preserveKernel)) {
            val kernel = pins.getValue("KERNEL")
            require(kernel.matches(Regex("""[0-9][0-9a-zA-Z._+-]*\.el${target.el}""")))
            put("KERNEL", kernel)
        }
    }
}

val ubuntu = RunnerType.UbuntuLatest
fun centos() = Container(plan.getValue("CENTOS"))
val read = mapOf(Permission.Contents to Mode.Read, Permission.Packages to Mode.Read)
val publish = read + (Permission.Packages to Mode.Write)
val login = mapOf("GH_TOKEN" to "\${{ github.token }}")
val checkout = CustomAction("actions", "checkout", "v4", inputs = mapOf("persist-credentials" to "false"))
fun download(name: String) = CustomAction("actions", "download-artifact", "v4",
    inputs = mapOf("name" to name, "path" to name))
fun upload(name: String, path: String) = CustomAction("actions", "upload-artifact", "v4",
    inputs = mapOf("name" to name, "path" to path, "if-no-files-found" to "error", "overwrite" to "true"))
class Candidate : JobOutputs() {
    var image by output()
    var kernel by output()
}
fun output(job: Job<Candidate>, field: String = "image") = "\${{ needs.${job.id}.outputs.$field }}"

fun WorkflowBuilder.packageJob(pkg: String, repo: String?, revision: String): Job<*> {
    val env = mutableMapOf("COMPONENT" to pkg, "SOURCE_SHA" to sha(revision))
    if (repo == null) {
        val fallback = pins["${key(pkg)}_UPSTREAM"]
        env["SOURCE_URL"] = if (fallback == null) "https://gitlab.com/CentOS/cloud/rpms/$pkg.git"
            else "https://github.com/$owner.git"
        if (fallback != null) env["SOURCE_BASE"] = sha(fallback)
    }
    return job(id = "rpm-$pkg", runsOn = ubuntu, container = centos(), timeoutMinutes = 240, env = env) {
        run(command = "dnf install -y git tar gzip")
        uses(action = checkout)
        if (repo != null) {
            run(command = "bash scripts/upstream-tools.sh")
            uses(action = CustomLocalAction("./.github/actions/build-upstream-rpm", mapOf(
                "repository" to repo, "component" to pkg, "os-version" to target.el,
                "spec-file" to (if (pkg == "kubernetes") "openshift.spec" else "$pkg.spec"),
                "revision" to revision)))
        } else run(command = "bash scripts/sig.sh")
        uses(action = upload("rpm-$pkg", if (repo == null) "rpmbuild/**/RPMS/**/*.rpm"
            else "source/*/_rpmbuild/RPMS/**/*.rpm"))
    }
}

fun WorkflowBuilder.repository(): Job<*> {
    val upstream = target.components.map { (name, repo) -> packageJob(name, repo, pins.getValue(key(name))) }
    val sig = target.sig.map { name ->
        val id = key(name)
        val revision = if ("${id}_UPSTREAM" in pins) required("${id}_SHA") else pins.getValue(id)
        packageJob(name, null, revision)
    }
    val assemble = job(id = "repository", runsOn = ubuntu, needs = upstream + sig) {
        uses(action = checkout)
        if (route == "compose") uses(action = CustomAction("actions", "checkout", "v4",
            inputs = mapOf("ref" to plan.getValue("OS_SHA"), "path" to "os", "persist-credentials" to "false")))
        uses(action = CustomAction("actions", "download-artifact", "v4",
            inputs = mapOf("pattern" to "rpm-*", "path" to "packages")))
        run(command = "sudo apt-get update && sudo apt-get install -y rpm createrepo-c")
        run(command = "python3 scripts/repository.py", env = mapOf("PROVIDERS" to target.providers.joinToString(" ")))
        uses(action = upload("repo", "repo"))
    }
    return job(id = "install", runsOn = ubuntu, needs = listOf(assemble), container = centos()) {
        run(command = "dnf install -y git tar gzip diffutils python3")
        uses(action = checkout)
        uses(action = download("repo"))
        run(command = "bash scripts/install.sh")
        uses(action = upload("rpm-report", "rpm-test-report"))
    }
}

fun WorkflowBuilder.candidate(id: String, deps: List<Job<*>>, inputs: Map<String, String> = emptyMap()) =
    job(id = id, runsOn = ubuntu, needs = deps, outputs = Candidate(), env = inputs, permissions = publish) {
        uses(action = checkout)
        if (id == "compose") {
            uses(action = download("repo"))
            uses(action = CustomAction("actions", "checkout", "v4",
                inputs = mapOf("ref" to plan.getValue("OS_SHA"), "path" to "os", "persist-credentials" to "false")))
        }
        run(id = "push", command = "bash scripts/image.sh $id", env = login)
        jobOutputs.image = "steps.push.outputs.image"
        jobOutputs.kernel = "steps.push.outputs.kernel"
        if (id == "compose") uses(action = upload("composition", "evidence"))
    }

fun WorkflowBuilder.kola(nodeRef: String, deps: List<Job<*>>) =
    job(id = "kola", runsOn = ubuntu, needs = deps, timeoutMinutes = 360,
        env = mapOf("NODE" to nodeRef),
        container = Container(plan.getValue("COSA"),
            options = listOf("--user 0", "--privileged", "--device /dev/kvm", "--device /dev/fuse", "--tmpfs /tmp"),
            volumes = listOf(VolumeMapping("/var/tmp", "/var/tmp")))) {
        uses(action = checkout)
        uses(action = CustomAction("actions", "checkout", "v4", inputs = mapOf(
            "repository" to "openshift/os", "ref" to plan.getValue("KOLA_SHA"), "path" to "openshift-os",
            "persist-credentials" to "false")))
        run(command = "bash scripts/kola.sh", env = login)
        uses(action = upload("kola-results", "\${{ runner.temp }}/kola-workdir/tmp"), condition = "always()")
    }

fun WorkflowBuilder.overlays(base: Job<Candidate>?) {
    val deps = listOfNotNull(base)
    val inputs = if (base == null) mapOf("SOURCE" to plan.getValue("UPSTREAM"))
        else mapOf("SOURCE" to output(base), "COMPOSED_KERNEL" to output(base, "kernel"))
    val node = candidate("node", deps, inputs)
    val toolkit = candidate("toolkit", deps, inputs)
    val refs = mapOf("NODE" to output(node), "DTK" to output(toolkit))
    val match = job(id = "match", runsOn = ubuntu, needs = listOf(node, toolkit), env = refs) {
        uses(action = checkout)
        run(command = "bash scripts/check-kernel.sh", env = login)
    }
    val kola = kola(output(node), listOf(node))
    job(id = "promote", runsOn = ubuntu, permissions = publish, env = refs,
        needs = listOf(node, toolkit, match, kola), concurrency = Concurrency("promote-${target.key}")) {
        uses(action = checkout)
        run(command = "sudo apt-get update && sudo apt-get install -y skopeo")
        run(command = "bash scripts/promote.sh", env = login)
    }
}

workflow(name = "OKD ${target.key} · $route", on = listOf(WorkflowDispatch()),
    targetFileName = "build.yml", gitRootDir = Path.of(required("RENDER_DIR")).toAbsolutePath(),
    permissions = read, env = plan, consistencyCheckJobConfig = ConsistencyCheckJobConfig.Disabled) {
    when (route) {
        "kola" -> kola(image(pins.getValue("TEST_NODE")), emptyList())
        "rpms" -> repository()
        "compose" -> overlays(candidate("compose", listOf(repository())))
        "reuse" -> overlays(null)
    }
}
