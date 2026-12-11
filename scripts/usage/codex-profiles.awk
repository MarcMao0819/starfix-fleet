# Emit only profile name, field name and identifier. The caller never receives
# provider definitions, comments, or values of other keys.
# Multiline strings, including those inside arrays, can contain apparent tables.
function multiline(line,    i, c, quote, triple, was_block) {
    was_block = block != ""
    if (!was_block && !index(line, "\"\"\"") && !index(line, "'''")) return 0
    for (i = 1; i <= length(line); i++) {
        c = substr(line, i, 1)
        triple = substr(line, i, 3)
        if (block != "") {
            if (block == "\"\"\"" && c == "\\") i++
            else if (triple == block) { block = ""; i += 2 }
        } else if (quote != "") {
            if (quote == "\"" && c == "\\") i++
            else if (c == quote) quote = ""
        } else if (c == "#") break
        else if (triple == "\"\"\"" || triple == "'''") { block = triple; was_block = 1; i += 2 }
        else if (c == "\"" || c == "'") quote = c
    }
    return was_block
}
{
    text = $0
    sub(/^[[:space:]]+/, "", text)
    if (multiline(text) || text ~ /^#/) next
    if (text ~ /^\[/) {
        section = 1
        profile = ""
        if (text !~ /^\[[[:space:]]*profiles[[:space:]]*\.[[:space:]]*("[^"\\\t]+"|'[^'\t]+'|[A-Za-z0-9_-]+)[[:space:]]*\][[:space:]]*(#.*)?$/) next
        sub(/^\[[[:space:]]*profiles[[:space:]]*\.[[:space:]]*/, "", text)
        sub(/[[:space:]]*\][[:space:]]*(#.*)?$/, "", text)
        if (text ~ /^["']/) text = substr(text, 2, length(text)-2)
        profile = text
        next
    }
    if (defaults ? section : profile == "") next
    if (text !~ /^(model|model_provider|model_reasoning_effort)[[:space:]]*=[[:space:]]*("[A-Za-z0-9._:\/+\-]+"|'[A-Za-z0-9._:\/+\-]+')[[:space:]]*(#.*)?$/) next
    field = text
    sub(/[[:space:]]*=.*/, "", field)
    sub(/^[^=]*=[[:space:]]*["']/, "", text)
    sub(/["'].*/, "", text)
    if (defaults ? field == "model_provider" : field == "model_reasoning_effort") next
    print profile "\t" field "\t" text
}
