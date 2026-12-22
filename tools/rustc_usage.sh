#!/usr/bin/env bash
# A RUSTC_WRAPPER that appends one line per compiler call to $LOG: seconds, user, system, peak memory in KB, crate, kind.
crate=- kind=- previous=
for word in "$@"; do
  case $previous in
    --crate-name) crate=$word ;;
    --crate-type) kind=$word ;;
  esac
  [ "$word" = --test ] && kind=test
  previous=$word
done
exec /usr/bin/time -q -a -o "$LOG" -f "%e\t%U\t%S\t%M\t$crate\t$kind" "$@"
