import kotlinx.serialization.json.*

data class SyncRequest(val name: String, val request: String, val rule: ForkRule) {
    val lock: String get() = rule.target
}

data class Source(val base: String, val fork: String? = null) {
    val maintained: Boolean get() = fork != null
}

fun validateSource(component: String, source: Source) {
    require(component.matches(Regex("[a-z0-9]+(?:-[a-z0-9]+)*"))) {
        "Invalid source component: $component"
    }
    require(source.base.matches(Regex("[a-f0-9]{40}"))) {
        "Invalid base for $component: ${source.base}"
    }
    source.fork?.let {
        require(it.matches(Regex("[A-Za-z0-9._+/-]+")) && '/' in it) {
            "Invalid fork for $component: $it"
        }
    }
}

fun ForkRule.toJsonObject(): JsonObject = buildJsonObject {
    put("target", target)
    put("kind", kind)
    put("url", url)
    put("branch", branch)
    put("upstreamUrl", upstreamUrl)
    put("upstreamBranch", upstreamBranch)
    putJsonArray("paths") { paths.forEach { add(it) } }
    putJsonObject("references") {
        for ((name, targetBranch) in references) put(name, targetBranch)
    }
}

fun ForkRule.toJson(): String = toJsonObject().toString()

fun pinsJson(pins: Map<String, String>): String = buildJsonObject {
    for ((name, value) in pins.toSortedMap()) {
        require((name == "UPSTREAM" && value.isEmpty()) ||
            value.matches(Regex("[A-Za-z0-9@./:_+-]+"))) { "Invalid $name" }
        put(name, value)
    }
}.toString()

fun sourcesJson(sources: Map<String, Source>): String = buildJsonObject {
    for ((component, source) in sources.toSortedMap()) {
        validateSource(component, source)
        putJsonObject(component) {
            put("base", source.base)
            source.fork?.let { put("fork", it) }
        }
    }
}.toString()

fun parseSources(json: String): Map<String, Source> =
    Json.parseToJsonElement(json).jsonObject.mapValues { (component, element) ->
        val fields = element.jsonObject
        require(fields.keys.all { it == "base" || it == "fork" } && "base" in fields) {
            "Invalid source fields for $component: ${fields.keys}"
        }
        fun string(name: String): String {
            val value = fields.getValue(name).jsonPrimitive
            require(value.isString) { "Expected a string for $component.$name" }
            return value.content
        }
        Source(string("base"), fields["fork"]?.let { string("fork") }).also { validateSource(component, it) }
    }

fun syncResultName(targetKey: String, component: String): String = "$targetKey-$component"

fun syncsJson(targetKey: String, requests: List<SyncRequest>): String {
    val results = requests.map { syncResultName(targetKey, it.name) }
    val duplicates = results.groupingBy { it }.eachCount().filterValues { it > 1 }.keys
    require(duplicates.isEmpty()) { "Duplicate sync result: $duplicates" }
    return buildJsonObject {
        putJsonArray("include") {
            for ((index, sync) in requests.withIndex()) {
                addJsonObject {
                    put("name", sync.name)
                    put("result", results[index])
                    put("lock", sync.lock)
                    put("request", sync.request)
                    put("rule", sync.rule.toJson())
                }
            }
        }
    }.toString()
}
