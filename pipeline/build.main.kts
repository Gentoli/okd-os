#!/usr/bin/env kotlinr
@file:Repository("https://repo.maven.apache.org/maven2/")
@file:DependsOn("io.github.typesafegithub:github-workflows-kt:4.0.0")
@file:DependsOn("org.jetbrains.kotlinx:kotlinx-serialization-json-jvm:1.11.0")
@file:Import("targets.kts")
@file:Import("plan-json.kts")

import io.github.typesafegithub.workflows.domain.*
import io.github.typesafegithub.workflows.domain.actions.*
import io.github.typesafegithub.workflows.domain.triggers.Push
import io.github.typesafegithub.workflows.dsl.*
import io.github.typesafegithub.workflows.yaml.ConsistencyCheckJobConfig
import java.io.File
import java.nio.file.Path
import kotlinx.serialization.json.*

// All strategy decisions happen at render time. Inputs are inert job outputs.
val target = targets.getValue(args.single())
fun required(name: String) = System.getenv(name)?.takeIf { it.isNotBlank() } ?: error("Missing $name")
val pins = Json.parseToJsonElement(required("PINS")).jsonObject.mapValues { (name, element) ->
    require(name.matches(Regex("[A-Z0-9_]+")))
    val value = element.jsonPrimitive
    require(value.isString) { "Expected a string for $name" }
    val text = value.content
    require((name == "UPSTREAM" && text.isEmpty()) ||
        text.matches(Regex("[A-Za-z0-9@./:_+-]+"))) { "Invalid $name" }
    text
}
val route = pins.getValue("STRATEGY")
require(route in listOf("compose", "reuse", "rpms", "kola"))
require(route != "compose" || target.canCompose)
val sources = parseSources(required("SOURCES_JSON"))

fun readSyncResults(directory: Path, maintained: Map<String, Source>): Map<String, String> {
    val names = maintained.keys.associateWith { syncResultName(target.key, it) }
    require(names.values.toSet().size == names.size) { "Duplicate sync result name" }
    val root = directory.toFile()
    require(root.isDirectory) { "Missing sync results directory: $directory" }
    val expected = names.values.map { "$it.sha" }.toSet()
    val actual = root.list()?.toSet() ?: error("Cannot list sync results directory: ${root.path}")
    require(actual == expected) {
        val missing = expected - actual
        val extra = actual - expected
        "Sync results must match maintained sources; missing=$missing extra=$extra"
    }
    return maintained.keys.associateWith { component ->
        val fileName = "${names.getValue(component)}.sha"
        val file = root.resolve(fileName)
        require(file.isFile) { "Sync result is not a file: $fileName" }
        sha(file.readText().removeSuffix("\n"))
    }
}

val maintained = sources.filterValues { it.maintained }
val results = if (maintained.isEmpty()) emptyMap() else {
    val directory = System.getenv("SYNC_RESULTS_DIR")?.takeIf { it.isNotBlank() }
        ?: error("Missing SYNC_RESULTS_DIR")
    readSyncResults(Path.of(directory), maintained)
}
val revisions = sources.mapValues { (name, source) ->
    if (source.maintained) results.getValue(name) else source.base
}
val needsImages = route != "rpms"
val owner = required("GITHUB_REPOSITORY").lowercase()
require(owner.matches(Regex("[a-z0-9_.-]+/[a-z0-9_.-]+")))
val forkRepo = MIRROR_REPO.lowercase()
val registry = "ghcr.io/${owner.substringBefore('/')}"
val plan = buildMap {
    put("TARGET", target.key)
    put("OKD_VERSION", target.version)
    put("STREAM", target.stream)
    put("EL", target.el)
    put("STRATEGY", route)
    put("REGISTRY", registry)
    if (route != "kola") put("CENTOS", image(pins.getValue("CENTOS")))
    if (needsImages) {
        put("PAYLOAD", image(pins.getValue("PAYLOAD")))
        put("RELEASE_TAG", pins.getValue("RELEASE_TAG"))
        put("RELEASE_SHA", sha(pins.getValue("RELEASE_SHA")))
        put("KOLA_SHA", sha(sources.getValue("os").base))
        put("VM", image(required("VM")))
        put("COSA", image(required("COSA")))
        val upstream = pins.getValue("UPSTREAM")
        if (upstream.isNotEmpty()) put("UPSTREAM", image(upstream))
        if (route == "reuse") image(upstream)
        pins["TOOLKIT"]?.let { put("TOOLKIT", image(it)) }
        if (route == "compose") {
            put("BASE", image(required("BASE")))
            put("OS_SHA", sha(revisions.getValue("os")))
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
val uvVersion = "0.14.0"
fun setupJust() = CustomAction("extractions", "setup-just", "v4",
    inputs = mapOf("just-version" to justVersion))
fun setupUv() = CustomAction("astral-sh", "setup-uv", "v9.0.0",
    inputs = mapOf("version" to uvVersion, "enable-cache" to "false"))
val hasUpstream = "UPSTREAM" in plan
val repositoryArtifactId = "\${{ needs.repository.outputs.artifact_id }}"
fun downloadRepository() = CustomAction("actions", "download-artifact", "v8",
    inputs = mapOf("artifact-ids" to repositoryArtifactId, "path" to "repo"))
fun upload(name: String, path: String) = CustomAction("actions", "upload-artifact", "v7",
    inputs = mapOf("name" to name, "path" to path, "if-no-files-found" to "error", "overwrite" to "true"))
class Candidate : JobOutputs() {
    var image by output()
    var kernel by output()
}
class RepositoryOutputs : JobOutputs() {
    var artifact_id by output()
}
fun output(job: Job<Candidate>, field: String = "image") = "\${{ needs.${job.id}.outputs.$field }}"

fun WorkflowBuilder.packageJob(rpm: Rpm): Job<*> {
    val name = rpm.name
    val spec = rpm.spec
    val builder = rpm.builder
    val source = sources.getValue(name)
    val revision = sha(revisions.getValue(name))
    val env = buildMap {
        put("COMPONENT", name)
        put("SOURCE_SHA", revision)
        put("SPEC", spec)
        put("GOTOOLCHAIN", "auto")
        if (source.maintained) put("SOURCE_BASE", sha(source.base))
        if (builder == Builder.SIG) put("SOURCE_URL", MIRROR_URL)
        if (builder == Builder.OC) {
            // Shallow checkouts have no release tags. Standalone RPM runs have no payload.
            val version = plan["RELEASE_TAG"]?.substringBefore('-') ?: "${target.version}.0"
            require(version.substringBeforeLast('.') == target.version && version.substringAfterLast('.').toUIntOrNull() != null)
            put("RPM_VERSION", version)
            put("SOURCE_GIT_TAG", "v$version-${revision.take(7)}")
        }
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
                    rpm -qp --qf '%{NAME} %{VERSION}\n' _output/rpms/*/*.rpm |
                        grep -Fx "openshift-clients ${'$'}RPM_VERSION"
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

fun WorkflowBuilder.repository(): Pair<Job<RepositoryOutputs>, Job<*>> {
    val rpms = (target.components + target.sig).map { packageJob(it) }
    val assemble = job(id = "repository", runsOn = ubuntu, needs = rpms,
        outputs = RepositoryOutputs()) {
        uses(action = checkout)
        if (route == "compose") uses(action = CustomAction("actions", "checkout", "v7",
            inputs = mapOf("repository" to forkRepo, "ref" to plan.getValue("OS_SHA"),
                           "path" to "os", "persist-credentials" to "false")))
        uses(action = CustomAction("actions", "download-artifact", "v8",
            inputs = mapOf("pattern" to "rpm-*", "path" to "packages")))
        uses(action = setupUv())
        run(command = "sudo apt-get update && sudo apt-get install -y rpm createrepo-c")
        run(command = "uv run scripts/runtime/repository.py", env = mapOf("PROVIDERS" to target.providers.joinToString(" ")))
        uses(id = "upload-repo", action = upload("repo", "repo"))
        jobOutputs.artifact_id = "steps.upload-repo.outputs.artifact-id"
    }
    val install = job(id = "install", runsOn = ubuntu, needs = listOf(assemble), container = centos()) {
        run(command = "dnf install -y git tar gzip diffutils python3")
        uses(action = checkout)
        run(name = "Require repository artifact ID", command = "test -n \"\$ARTIFACT_ID\"",
            env = mapOf("ARTIFACT_ID" to repositoryArtifactId))
        uses(action = downloadRepository())
        uses(action = setupJust())
        run(command = "just install run")
        uses(action = upload("rpm-report", "rpm-test-report"), condition = "!cancelled()")
    }
    return assemble to install
}

fun WorkflowBuilder.candidate(id: String, deps: List<Job<*>>, inputs: Map<String, String> = emptyMap()) =
    job(id = id, runsOn = ubuntu, needs = deps, outputs = Candidate(), env = inputs, permissions = publish) {
        uses(action = checkout)
        if (id == "compose") {
            run(name = "Require repository artifact ID", command = "test -n \"\$ARTIFACT_ID\"",
                env = mapOf("ARTIFACT_ID" to repositoryArtifactId))
            uses(action = downloadRepository())
            uses(action = CustomAction("actions", "checkout", "v7",
                inputs = mapOf("repository" to forkRepo, "ref" to plan.getValue("OS_SHA"),
                               "path" to "os", "persist-credentials" to "false")))
        }
        uses(action = setupJust())
        run(id = "push", command = "just image build $id", env = login)
        jobOutputs.image = "steps.push.outputs.image"
        if (id == "compose") {
            jobOutputs.kernel = "steps.push.outputs.kernel"
            uses(action = upload("composition", "evidence"), condition = "!cancelled()")
        }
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
        run(command = "just kola fetch-vm")
        run(command = "just kola run okd")
        if (hasUpstream) run(command = "just kola fetch-oci upstream && just kola run upstream",
            continueOnError = true)
        uses(action = upload("kola-results", "\${{ runner.temp }}/kola-workdir/tmp"), condition = "always()")
    }

fun WorkflowBuilder.overlays(base: Job<Candidate>?) {
    val deps = listOfNotNull(base)
    val inputs = if (base == null) mapOf("SOURCE" to plan.getValue("UPSTREAM"))
        else mapOf("SOURCE" to output(base), "COMPOSED_KERNEL" to output(base, "kernel"))
    val node = candidate("node", deps, inputs)
    val toolkit = candidate("toolkit", deps, inputs)
    val refs = mapOf("NODE" to output(node), "DTK" to output(toolkit))
    val expectedKernel = plan["KERNEL"] ?: output(requireNotNull(base), "kernel")
    val match = job(id = "match", runsOn = ubuntu, needs = listOfNotNull(node, toolkit, base),
        env = refs + ("EXPECTED_KERNEL" to expectedKernel)) {
        uses(action = checkout)
        uses(action = setupJust())
        run(command = "just check-kernel check", env = login)
    }
    val kola = kola(output(node), listOf(node))
    job(id = "promote", runsOn = ubuntu, permissions = publish, env = refs,
        needs = listOf(node, toolkit, match, kola),
        concurrency = Concurrency("render-release-${target.key}", cancelInProgress = false)) {
        uses(action = checkout)
        uses(action = setupJust())
        run(command = "sudo apt-get update && sudo apt-get install -y skopeo")
        run(command = "just promote run", env = login)
    }
}

workflow(name = "OKD ${target.key} · $route", on = listOf(Push(branches = listOf("rendered/**"))),
    targetFileName = "build.yaml", gitRootDir = Path.of(required("RENDER_DIR")).toAbsolutePath(),
    concurrency = Concurrency("build-\${{ github.ref_name }}", cancelInProgress = false),
    permissions = read, env = plan, consistencyCheckJobConfig = ConsistencyCheckJobConfig.Disabled) {
    when (route) {
        "kola" -> kola(image(pins.getValue("TEST_NODE")), emptyList())
        "rpms" -> repository()
        "compose" -> {
            val (repositoryJob, installJob) = repository()
            overlays(candidate("compose", listOf<Job<*>>(repositoryJob, installJob)))
        }
        "reuse" -> overlays(null)
    }
}
