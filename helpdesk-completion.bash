#!/usr/bin/env bash
#
# Bash completion for helpdesk-cli.
#
# Load it for the current shell:
#   source helpdesk-completion.bash
#
# Or install it system-wide (name it "helpdesk" without the .bash suffix):
#   sudo cp helpdesk-completion.bash /etc/bash_completion.d/helpdesk
#
# The completion covers every subcommand and option in helpdesk.py, validates
# enum choices, and reads tickets.json, templates.json, assignment_rules.json,
# and recurring.json when Python is available for dynamic values.

_helpdesk_completion_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)

_helpdesk_commands="create templates list view update search report sla export recurring notifications project interactive dashboard delete"

# Run a Python interpreter without assuming a specific executable name.
_helpdesk_python() {
    if command -v python3 >/dev/null 2>&1; then
        python3 "$@"
    elif command -v python >/dev/null 2>&1; then
        python "$@"
    else
        return 1
    fi
}

# Print a top-level JSON object's keys.
_helpdesk_json_keys() {
    local file=$1
    [[ -r $file ]] || return 0
    _helpdesk_python -c '
import json
import sys

try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(0)

if isinstance(data, dict):
    for key in data:
        print(key)
' "$file" 2>/dev/null
}

# Print the "id" field from every object in a JSON array.
_helpdesk_json_ids() {
    local file=$1
    [[ -r $file ]] || return 0
    _helpdesk_python -c '
import json
import sys

try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(0)

if isinstance(data, list):
    for item in data:
        if isinstance(item, dict) and item.get("id"):
            print(item["id"])
' "$file" 2>/dev/null
}

# Print assignment rules' keys and values (categories and team names).
_helpdesk_assignment_values() {
    local file=$1
    [[ -r $file ]] || return 0
    _helpdesk_python -c '
import json
import sys

try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(0)

seen = set()
if isinstance(data, dict):
    for value in list(data.keys()) + list(data.values()):
        if isinstance(value, str) and value not in seen:
            seen.add(value)
            print(value)
' "$file" 2>/dev/null
}

# Locate a data file referenced by helpdesk.py. Prefer the working directory,
# then fall back to the directory containing this completion script.
_helpdesk_data_file() {
    local name=$1
    if [[ -r $name ]]; then
        printf '%s\n' "$name"
        return 0
    fi
    if [[ -n ${_helpdesk_completion_dir-} && -r $_helpdesk_completion_dir/$name ]]; then
        printf '%s\n' "$_helpdesk_completion_dir/$name"
        return 0
    fi
    return 1
}

# Find the subcommand, skipping global options and the value of --file.
_helpdesk_command() {
    local i word
    local skip_value=0
    for ((i = 1; i < COMP_CWORD; i++)); do
        word=${COMP_WORDS[i]}
        if ((skip_value)); then
            skip_value=0
            continue
        fi
        case $word in
            --file | --projects)
                skip_value=1
                ;;
            --file=* | --projects=* | --no-color | -h | --help)
                ;;
            -*)
                ;;
            *)
                printf '%s\n' "$word"
                return 0
                ;;
        esac
    done
    return 0
}

# Find the --file value in effect, defaulting to tickets.json.
_helpdesk_ticket_file() {
    local i word
    local file="tickets.json"
    for ((i = 1; i < COMP_CWORD; i++)); do
        word=${COMP_WORDS[i]}
        case $word in
            --file)
                if ((i + 1 < COMP_CWORD)); then
                    file=${COMP_WORDS[i + 1]}
                fi
                ;;
            --file=*)
                file=${word#--file=}
                ;;
        esac
    done
    printf '%s\n' "$file"
}

# Find the --projects value in effect, defaulting to ./projects.
_helpdesk_projects_dir() {
    local i word
    local dir="projects"
    for ((i = 1; i < COMP_CWORD; i++)); do
        word=${COMP_WORDS[i]}
        case $word in
            --projects)
                if ((i + 1 < COMP_CWORD)); then
                    dir=${COMP_WORDS[i + 1]}
                fi
                ;;
            --projects=*)
                dir=${word#--projects=}
                ;;
        esac
    done
    printf '%s\n' "$dir"
}

# Print the names of project subdirectories.
_helpdesk_project_slugs() {
    local dir path
    dir=$(_helpdesk_projects_dir)
    [[ -d $dir ]] || return 0
    for path in "$dir"/*/; do
        [[ -d $path ]] || continue
        basename "$path"
    done
}

# Print the project action (list/create/view/search/add) if present.
_helpdesk_project_action() {
    local i word
    local seen_project=0
    local skip_value=0
    for ((i = 1; i < COMP_CWORD; i++)); do
        word=${COMP_WORDS[i]}
        if ((skip_value)); then
            skip_value=0
            continue
        fi
        case $word in
            --file | --projects)
                skip_value=1
                continue
                ;;
        esac
        if ((seen_project)); then
            case $word in
                -*)
                    ;;
                *)
                    printf '%s\n' "$word"
                    return 0
                    ;;
            esac
        elif [[ $word == project ]]; then
            seen_project=1
        fi
    done
    return 0
}

# Complete filesystem paths, optionally prefixing each result (--file=...).
_helpdesk_complete_files() {
    local cur=$1
    local prefix=${2-}
    local IFS=$'\n'
    local i
    COMPREPLY=($(compgen -f -- "$cur"))
    for i in "${!COMPREPLY[@]}"; do
        if [[ -d ${COMPREPLY[i]} ]]; then
            COMPREPLY[i]+=/
        fi
        if [[ -n $prefix ]]; then
            COMPREPLY[i]="$prefix${COMPREPLY[i]}"
        fi
    done
}

# Complete words that begin with $1. Remaining arguments are the candidates.
_helpdesk_complete_words() {
    local cur=$1
    local prefix=${2-}
    shift 2
    local word
    COMPREPLY=()
    for word in "$@"; do
        if [[ $word == "$cur"* ]]; then
            COMPREPLY+=("$prefix$word")
        fi
    done
}

# Complete newline-separated values produced by a helper function.
# Usage: _helpdesk_complete_from <cur> <prefix> <helper> [helper args...]
_helpdesk_complete_from() {
    local cur=$1
    local prefix=$2
    shift 2
    local value
    COMPREPLY=()
    while IFS= read -r value; do
        [[ -z $value ]] && continue
        if [[ $value == "$cur"* ]]; then
            COMPREPLY+=("$prefix$value")
        fi
    done < <("$@")
}

# Options accepted by each subcommand.
_helpdesk_options_for() {
    case $1 in
        create)
            printf '%s\n' "--template --assign -h --help"
            ;;
        templates)
            printf '%s\n' "--add -h --help"
            ;;
        list | view | update | delete | sla | notifications | interactive)
            printf '%s\n' "-h --help"
            ;;
        search)
            printf '%s\n' "--category --priority --status --keyword --assigned-to -h --help"
            ;;
        report | export)
            printf '%s\n' "--output -h --help"
            ;;
        recurring)
            printf '%s\n' "--add --list --pause --resume --delete --run -h --help"
            ;;
        project)
            printf '%s\n' "list create view search add -h --help"
            ;;
        dashboard)
            printf '%s\n' "--port -h --help"
            ;;
        *)
            printf '%s\n' "-h --help"
            ;;
    esac
}

_helpdesk() {
    local cur prev cmd
    local data_file
    COMPREPLY=()
    cur=${COMP_WORDS[COMP_CWORD]}
    prev=${COMP_WORDS[COMP_CWORD - 1]}
    cmd=$(_helpdesk_command)

    # Inline values: --option=value
    local inline_opt=""
    if [[ $cur == --*=* ]]; then
        inline_opt=${cur%%=*}
        cur=${cur#*=}
        case $inline_opt in
            --file | --projects | --output)
                _helpdesk_complete_files "$cur" "$inline_opt="
                return
                ;;
            --template)
                data_file=$(_helpdesk_data_file templates.json)
                _helpdesk_complete_from "$cur" "$inline_opt=" _helpdesk_json_keys "$data_file"
                return
                ;;
            --assign | --assigned-to)
                data_file=$(_helpdesk_data_file assignment_rules.json)
                _helpdesk_complete_from "$cur" "$inline_opt=" _helpdesk_assignment_values "$data_file"
                return
                ;;
            --category)
                _helpdesk_complete_words "$cur" "$inline_opt=" hardware software network av-equipment account other
                return
                ;;
            --priority)
                _helpdesk_complete_words "$cur" "$inline_opt=" low medium high critical
                return
                ;;
            --status)
                _helpdesk_complete_words "$cur" "$inline_opt=" open in-progress resolved closed
                return
                ;;
            --pause | --resume | --delete)
                data_file=$(_helpdesk_data_file recurring.json)
                _helpdesk_complete_from "$cur" "$inline_opt=" _helpdesk_json_ids "$data_file"
                return
                ;;
        esac
    fi

    # Values for options that consume the next word.
    case $prev in
        --file | --projects)
            _helpdesk_complete_files "$cur"
            return
            ;;
        --output)
            _helpdesk_complete_files "$cur"
            return
            ;;
        --template)
            data_file=$(_helpdesk_data_file templates.json)
            _helpdesk_complete_from "$cur" "" _helpdesk_json_keys "$data_file"
            return
            ;;
        --assign | --assigned-to)
            data_file=$(_helpdesk_data_file assignment_rules.json)
            _helpdesk_complete_from "$cur" "" _helpdesk_assignment_values "$data_file"
            return
            ;;
        --category)
            _helpdesk_complete_words "$cur" "" hardware software network av-equipment account other
            return
            ;;
        --priority)
            _helpdesk_complete_words "$cur" "" low medium high critical
            return
            ;;
        --status)
            _helpdesk_complete_words "$cur" "" open in-progress resolved closed
            return
            ;;
        --pause | --resume | --delete)
            data_file=$(_helpdesk_data_file recurring.json)
            _helpdesk_complete_from "$cur" "" _helpdesk_json_ids "$data_file"
            return
            ;;
        --port)
            # Numeric value; nothing useful to suggest.
            return
            ;;
    esac

    # Before the subcommand: complete global options or command names.
    if [[ -z $cmd ]]; then
        if [[ $cur == -* ]]; then
            _helpdesk_complete_words "$cur" "" --file --projects --no-color -h --help
        else
            # shellcheck disable=SC2086
            _helpdesk_complete_words "$cur" "" $_helpdesk_commands
        fi
        return
    fi

    # Project subcommands and slugs.
    if [[ $cmd == project ]]; then
        local paction
        paction=$(_helpdesk_project_action)
        if [[ -z $paction || " list create view search add " != *" $paction "* ]]; then
            if [[ $cur == -* ]]; then
                _helpdesk_complete_words "$cur" "" -h --help
            else
                _helpdesk_complete_words "$cur" "" list create view search add
            fi
            return
        fi

        case $paction in
            view)
                if [[ $cur == -* ]]; then
                    _helpdesk_complete_words "$cur" "" -h --help
                else
                    _helpdesk_complete_from "$cur" "" _helpdesk_project_slugs
                fi
                return
                ;;
            add)
                if [[ $cur == -* ]]; then
                    _helpdesk_complete_words "$cur" "" --category --priority -h --help
                else
                    _helpdesk_complete_from "$cur" "" _helpdesk_project_slugs
                fi
                return
                ;;
            list | create | search)
                if [[ $cur == -* ]]; then
                    _helpdesk_complete_words "$cur" "" -h --help
                fi
                return
                ;;
        esac
    fi

    # Option names for the selected subcommand.
    local opts
    opts=$(_helpdesk_options_for "$cmd")
    if [[ $cur == -* ]]; then
        # shellcheck disable=SC2086
        _helpdesk_complete_words "$cur" "" $opts
        return
    fi

    # Ticket IDs are positional arguments for view, update, and delete.
    case $cmd in
        view | update | delete)
            data_file=$(_helpdesk_ticket_file)
            _helpdesk_complete_from "$cur" "" _helpdesk_json_ids "$data_file"
            return
            ;;
    esac

    # With no positional completion available, show flags on an empty word.
    if [[ -z $cur ]]; then
        # shellcheck disable=SC2086
        _helpdesk_complete_words "" "" $opts
    fi
}

complete -F _helpdesk helpdesk
complete -F _helpdesk helpdesk.py
