#!/usr/bin/env kotlinr
@file:Repository("https://repo.maven.apache.org/maven2/")
@file:DependsOn("io.github.typesafegithub:github-workflows-kt:4.0.0")
@file:Import("targets.kts")

import io.github.typesafegithub.workflows.domain.*
import io.github.typesafegithub.workflows.domain.actions.*
import io.github.typesafegithub.workflows.domain.triggers.Push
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
val forkRepo = MIRROR_REPO.lowercase()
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
val checkout = CustomAction("actions", "checkout", "v7", inputs = mapOf("persist-credentials" to "false"))
val justVersion = "1.60.0"
fun setupJust() = CustomAction("extractions", "setup-just", "v4",
    inputs = mapOf("just-version" to justVersion))
val hasUpstream = "UPSTREAM" in plan
fun download(name: String) = CustomAction("actions", "download-artifact", "v8",
    inputs = mapOf("name" to name, "path" to name))
fun upload(name: String, path: String) = CustomAction("actions", "upload-artifact", "v7",
    inputs = mapOf("name" to name, "path" to path, "if-no-files-found" to "error", "overwrite" to "true"))
class Candidate : JobOutputs() {
    var image by output()
    var kernel by output()
}
fun output(job: Job<Candidate>, field: String = "image") = "\${{ needs.${job.id}.outputs.$field }}"

fun WorkflowBuilder.packageJob(rpm: Rpm): Job<*> {
    val (name, repo, spec, builder, fork) = rpm
    val id = key(name)
    val maintained = fork != null || (builder == Builder.SIG && "${id}_UPSTREAM" in pins)
    val revision = sha(if (maintained) required("${id}_SHA") else pins.getValue(id))
    val env = mutableMapOf("COMPONENT" to name, "SOURCE_SHA" to revision, "SPEC" to spec,
                           "GOTOOLCHAIN" to "auto")
    if (maintained) env["SOURCE_BASE"] = sha(pins.getValue("${id}_UPSTREAM"))
    if (builder == Builder.SIG) env["SOURCE_URL"] = MIRROR_URL
    if (builder == Builder.OC) {
        // Shallow checkouts have no release tags. Standalone RPM runs have no payload.
        val version = plan["RELEASE_TAG"]?.substringBefore('-') ?: "${target.version}.0"
        require(version.substringBeforeLast('.') == target.version && version.substringAfterLast('.').toUIntOrNull() != null)
        env["RPM_VERSION"] = version
        env["SOURCE_GIT_TAG"] = "v$version-${revision.take(7)}"
    }
    return job(id = "rpm-$name", runsOn = ubuntu, container = centos(), timeoutMinutes = 240, env = env) {
        run(command = "dnf install -y git tar gzip dnf-plugins-core")
        uses(action = checkout)
        if (builder == Builder.SIG) {
            uses(action = setupJust())
            run(command = "just sig build")
        } else {
            uses(action = CustomAction("actions", "checkout", "v7", inputs = mapOf(
                "repository" to forkRepo, "ref" to revision,
                "path" to "source", "persist-credentials" to "false")))
            run(command = "git config --global --add safe.directory \"\$GITHUB_WORKSPACE/source\"")
            val tools = if (builder == Builder.KUBERNETES) " createrepo_c" else ""
            run(command = """
                dnf config-manager --set-enabled crb
                dnf install -y rpm-build gcc gcc-c++ make golang$tools
                dnf builddep -y source/$spec
            """.trimIndent())
            when (builder) {
                Builder.KUBERNETES -> run(command = "cd source && SKIP_DIST=0 ./openshift-hack/build-rpms.sh")
                Builder.OC -> run(command = """
                    GOBIN=/usr/local/bin go install github.com/josephspurrier/goversioninfo/cmd/goversioninfo@v1.7.0
                    cd source
                    make rpm-build RPM_BUILDFLAGS=-bb RPM_VERSION="${'$'}RPM_VERSION" \
                        SOURCE_GIT_TAG="${'$'}SOURCE_GIT_TAG" SOURCE_GIT_COMMIT="${'$'}SOURCE_SHA"
                """.trimIndent())
                Builder.PROVIDER -> {
                    uses(action = setupJust())
                    run(command = "cd source && just --justfile ../justfile provider build")
                }
                Builder.SIG -> error("External RPM in OpenShift build")
            }
        }
        uses(action = upload("rpm-$name", builder.artifacts))
    }
}

fun WorkflowBuilder.repository(): Job<*> {
    val rpms = (target.components + target.sig).map { packageJob(it) }
    val assemble = job(id = "repository", runsOn = ubuntu, needs = rpms) {
        uses(action = checkout)
        if (route == "compose") uses(action = CustomAction("actions", "checkout", "v7",
            inputs = mapOf("repository" to forkRepo, "ref" to plan.getValue("OS_SHA"),
                           "path" to "os", "persist-credentials" to "false")))
        uses(action = CustomAction("actions", "download-artifact", "v8",
            inputs = mapOf("pattern" to "rpm-*", "path" to "packages")))
        run(command = "sudo apt-get update && sudo apt-get install -y rpm createrepo-c")
        run(command = "python3 scripts/repository.py", env = mapOf("PROVIDERS" to target.providers.joinToString(" ")))
        uses(action = upload("repo", "repo"))
    }
    return job(id = "install", runsOn = ubuntu, needs = listOf(assemble), container = centos()) {
        run(command = "dnf install -y git tar gzip diffutils python3")
        uses(action = checkout)
        uses(action = download("repo"))
        uses(action = setupJust())
        run(command = "just install run")
        uses(action = upload("rpm-report", "rpm-test-report"))
    }
}

fun WorkflowBuilder.candidate(id: String, deps: List<Job<*>>, inputs: Map<String, String> = emptyMap()) =
    job(id = id, runsOn = ubuntu, needs = deps, outputs = Candidate(), env = inputs, permissions = publish) {
        uses(action = checkout)
        if (id == "compose") {
            uses(action = download("repo"))
            uses(action = CustomAction("actions", "checkout", "v7",
                inputs = mapOf("repository" to forkRepo, "ref" to plan.getValue("OS_SHA"),
                               "path" to "os", "persist-credentials" to "false")))
        }
        uses(action = setupJust())
        run(id = "push", command = "just image build $id", env = login)
        jobOutputs.image = "steps.push.outputs.image"
        jobOutputs.kernel = "steps.push.outputs.kernel"
        if (id == "compose") uses(action = upload("composition", "evidence"))
    }

fun repoSlug(url: String): String {
    val prefix = "https://github.com/"
    require(url.startsWith(prefix) && url.endsWith(".git")) { "Expected GitHub repository URL: $url" }
    return url.removePrefix(prefix).removeSuffix(".git").lowercase()
}

fun WorkflowBuilder.kola(nodeRef: String, deps: List<Job<*>>) =
    job(id = "kola", runsOn = ubuntu, needs = deps, timeoutMinutes = 360,
        env = mapOf("NODE" to nodeRef),
        container = Container(plan.getValue("COSA"),
            options = listOf("--user 0", "--privileged", "--device /dev/kvm", "--device /dev/fuse", "--tmpfs /tmp"),
            volumes = listOf(VolumeMapping("/var/tmp", "/var/tmp")))) {
        uses(action = checkout)
        val osRepo = repoSlug(forkRules.getValue(osFork(target.version)).url)
        uses(action = CustomAction("actions", "checkout", "v7", inputs = mapOf(
            "repository" to osRepo, "ref" to plan.getValue("KOLA_SHA"), "path" to "openshift-os",
            "persist-credentials" to "false")))
        uses(action = setupJust())
        run(command = "just kola setup-host")
        run(command = "just kola setup-workdir")
        run(command = "just kola login", env = login)
        run(command = "just kola fetch-oci okd")
        if (hasUpstream) run(command = "just kola fetch-oci upstream")
        run(command = "just kola fetch-vm")
        run(command = "just kola run okd")
        if (hasUpstream) run(command = "just kola run upstream || echo '::warning::Kola tests failed for the upstream comparison image.'")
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
        uses(action = setupJust())
        run(command = "just check-kernel check", env = login)
    }
    val kola = kola(output(node), listOf(node))
    job(id = "promote", runsOn = ubuntu, permissions = publish, env = refs,
        needs = listOf(node, toolkit, match, kola), concurrency = Concurrency("promote-${target.key}")) {
        uses(action = checkout)
        uses(action = setupJust())
        run(command = "sudo apt-get update && sudo apt-get install -y skopeo")
        run(command = "just promote run", env = login)
    }
}

workflow(name = "OKD ${target.key} · $route", on = listOf(Push(branches = listOf("rendered/**"))),
    targetFileName = "build.yaml", gitRootDir = Path.of(required("RENDER_DIR")).toAbsolutePath(),
    concurrency = Concurrency("build-${target.key}", cancelInProgress = false),
    permissions = read, env = plan, consistencyCheckJobConfig = ConsistencyCheckJobConfig.Disabled) {
    when (route) {
        "kola" -> kola(image(pins.getValue("TEST_NODE")), emptyList())
        "rpms" -> repository()
        "compose" -> overlays(candidate("compose", listOf(repository())))
        "reuse" -> overlays(null)
    }
}
