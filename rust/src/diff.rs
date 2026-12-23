//! The changes between two snapshots and the paths
//! that differ (`differing`). The walk uses an explicit stack.

use pyo3::prelude::*;

use crate::node::{nodes_equal, Counterpart, Key, Node};

/// How the answer is asked for.
#[derive(Clone, Copy)]
pub struct Mode {
    /// 7.2: the answer for a reader, a vanished key is named with None.
    pub report: bool,
    /// A changed nested map is written whole.
    pub replace_objects: bool,
}

/// One entry of the answer: the path and the new value (None is a null).
pub type Change<'a> = (String, Option<&'a Node>);

/// Does the old map have a key that the new one has not (a key that held
/// null counts)?
fn drops_a_key(old: &[(Key, Node)], new: &[(Key, Node)]) -> bool {
    let mut kept = Counterpart::in_map(new);
    !old.iter()
        .enumerate()
        .all(|(place, (key, _))| kept.of(place, key).is_some())
}

/// Does `key` contain a `.` or start with `$`? MongoDB interprets `.` as a
/// path separator and leading `$` as an operator / positional segment in `$set`
/// paths, so a map holding such a key must be replaced whole rather than
/// descended into.
fn is_unsafe_key(key: &str) -> bool {
    key.contains('.') || key.starts_with('$')
}

/// Does `entries` hold a key that cannot be addressed safely in a dotted path?
fn has_unsafe_key(entries: &[(Key, Node)]) -> bool {
    entries.iter().any(|(key, _)| is_unsafe_key(key.text()))
}

fn path_of(prefix: &str, key: &str) -> String {
    let mut path = String::with_capacity(prefix.len() + key.len() + 1);
    if !prefix.is_empty() {
        path.push_str(prefix);
        path.push('.');
    }
    path.push_str(key);
    path
}
struct Level<'a> {
    old: &'a [(Key, Node)],
    seen: Counterpart<'a>,
    new: &'a [(Key, Node)],
    prefix: String,
    next: usize,
}

/// The changes from `old` to `new`, both maps; `{}` for anything else.
pub fn changes<'a>(py: Python<'_>, old: &'a Node, new: &'a Node, mode: Mode) -> Vec<Change<'a>> {
    let (Node::Map(old), Node::Map(new)) = (old, new) else {
        return Vec::new();
    };
    let mut out: Vec<Change<'a>> = Vec::new();
    // 7.1 property 4: the top map lost a key, every key of the new map
    if !mode.report && drops_a_key(old, new) {
        for (key, node) in new {
            out.push((key.text().to_string(), Some(node)));
        }
        return out;
    }
    let mut stack = vec![Level {
        old,
        seen: Counterpart::in_map(old),
        new,
        prefix: String::new(),
        next: 0,
    }];
    while let Some(level) = stack.last_mut() {
        if level.next >= level.new.len() {
            if mode.report {
                // the vanished keys of this map, in the order of the old map
                let mut present = Counterpart::in_map(level.new);
                for (place, (key, _)) in level.old.iter().enumerate() {
                    if present.of(place, key).is_none() {
                        out.push((path_of(&level.prefix, key.text()), None));
                    }
                }
            }
            stack.pop();
            continue;
        }
        let index = level.next;
        level.next += 1;
        let (key, new_node) = &level.new[index];
        let path = path_of(&level.prefix, key.text());
        let Some(old_node) = level.seen.of(index, key) else {
            // a key that was missing counts as null before
            if !new_node.is_null() {
                out.push((path, Some(new_node)));
            } else if mode.report {
                out.push((path, None));
            }
            continue;
        };
        match (old_node, new_node) {
            (Node::Map(old_map), Node::Map(new_map)) => {
                if !mode.report && drops_a_key(old_map, new_map) {
                    out.push((path, Some(new_node)));
                } else if mode.replace_objects
                    || (!mode.report
                        && (is_unsafe_key(key.text()) || has_unsafe_key(new_map)))
                {
                    if !nodes_equal(py, old_node, new_node) {
                        out.push((path, Some(new_node)));
                    }
                } else {
                    stack.push(Level {
                        old: old_map,
                        seen: Counterpart::in_map(old_map),
                        new: new_map,
                        prefix: path,
                        next: 0,
                    });
                }
            }
            _ => {
                if !nodes_equal(py, old_node, new_node) {
                    out.push((path, Some(new_node)));
                }
            }
        }
    }
    out
}

fn follow<'a>(root: &'a Node, path: &str) -> Option<&'a Node> {
    let mut node = root;
    for part in path.split('.') {
        match node {
            Node::Map(entries) => {
                node = &entries.iter().find(|(key, _)| key.text() == part)?.1;
            }
            _ => return None,
        }
    }
    Some(node)
}

/// The positions in `paths` whose value differs; a missing value counts as
/// null on both sides.
/// The positions in `paths` (text, one after the other) whose value differs.
pub fn differing<'a>(
    py: Python<'_>,
    old: &Node,
    new: &Node,
    paths: impl IntoIterator<Item = &'a str>,
) -> Vec<usize> {
    let mut positions = Vec::new();
    for (position, path) in paths.into_iter().enumerate() {
        let before = follow(old, path);
        let after = follow(new, path);
        let differs = match (before, after) {
            (None, None) => false,
            (None, Some(node)) | (Some(node), None) => !node.is_null(),
            (Some(first), Some(second)) => !nodes_equal(py, first, second),
        };
        if differs {
            positions.push(position);
        }
    }
    positions
}

/// The top level keys of `old` that `new` has not, in the order of `old`.
pub fn removed_keys(old: &Node, new: &Node) -> Vec<String> {
    let (Node::Map(old), Node::Map(new)) = (old, new) else {
        return Vec::new();
    };
    let mut kept = Counterpart::in_map(new);
    old.iter()
        .enumerate()
        .filter(|(place, (key, _))| kept.of(*place, key).is_none())
        .map(|(_, (key, _))| key.text().to_string())
        .collect()
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use super::*;

    fn map(entries: Vec<(&str, Node)>) -> Node {
        Node::Map(
            entries
                .into_iter()
                .map(|(k, v)| (Key::Text(Arc::from(k)), v))
                .collect(),
        )
    }

    fn assert_changes(old: &Node, new: &Node, mode: Mode, expected: &[(&str, Option<Node>)]) {
        pyo3::prepare_freethreaded_python();
        Python::with_gil(|py| {
            let actual = changes(py, old, new, mode);
            let actual_paths: Vec<&str> = actual.iter().map(|(p, _)| p.as_str()).collect();
            let expected_paths: Vec<&str> = expected.iter().map(|(p, _)| *p).collect();
            assert_eq!(actual_paths, expected_paths, "emitted paths mismatch");
            for ((path, actual_node), (_, expected_node)) in actual.iter().zip(expected.iter()) {
                match (actual_node, expected_node) {
                    (None, None) => {}
                    (Some(actual_val), Some(expected_val)) => {
                        assert!(
                            nodes_equal(py, actual_val, expected_val),
                            "emitted value mismatch at path '{path}'"
                        );
                    }
                    (actual_opt, expected_opt) => {
                        panic!(
                            "emitted Some/None mismatch at path '{path}': got is_some={}, expected is_some={}",
                            actual_opt.is_some(),
                            expected_opt.is_some()
                        );
                    }
                }
            }
        });
    }

    const WRITE_MODE: Mode = Mode {
        report: false,
        replace_objects: false,
    };

    const REPORT_MODE: Mode = Mode {
        report: true,
        replace_objects: false,
    };

    #[test]
    fn dotted_key_modified_replaces_parent_map() {
        let old = map(vec![("meta", map(vec![("a.b", Node::Int(1))]))]);
        let new = map(vec![("meta", map(vec![("a.b", Node::Int(2))]))]);

        assert_changes(
            &old,
            &new,
            WRITE_MODE,
            &[("meta", Some(map(vec![("a.b", Node::Int(2))])))],
        );
        assert_changes(
            &old,
            &new,
            REPORT_MODE,
            &[("meta.a.b", Some(Node::Int(2)))],
        );
    }

    #[test]
    fn dotted_key_added_replaces_parent_map() {
        let old = map(vec![("meta", map(vec![("ok", Node::Int(1))]))]);
        let new = map(vec![(
            "meta",
            map(vec![("ok", Node::Int(1)), ("a.b", Node::Int(2))]),
        )]);

        assert_changes(
            &old,
            &new,
            WRITE_MODE,
            &[(
                "meta",
                Some(map(vec![("ok", Node::Int(1)), ("a.b", Node::Int(2))])),
            )],
        );
        assert_changes(
            &old,
            &new,
            REPORT_MODE,
            &[("meta.a.b", Some(Node::Int(2)))],
        );
    }

    #[test]
    fn dotted_key_added_to_empty_map_replaces_parent_map() {
        let old = map(vec![("meta", map(vec![]))]);
        let new = map(vec![("meta", map(vec![("a.b", Node::Int(1))]))]);

        assert_changes(
            &old,
            &new,
            WRITE_MODE,
            &[("meta", Some(map(vec![("a.b", Node::Int(1))])))],
        );
        assert_changes(
            &old,
            &new,
            REPORT_MODE,
            &[("meta.a.b", Some(Node::Int(1)))],
        );
    }

    #[test]
    fn dotted_key_removed_replaces_parent_map() {
        let old = map(vec![(
            "meta",
            map(vec![("a.b", Node::Int(1)), ("ok", Node::Int(1))]),
        )]);
        let new = map(vec![("meta", map(vec![("ok", Node::Int(1))]))]);

        assert_changes(
            &old,
            &new,
            WRITE_MODE,
            &[("meta", Some(map(vec![("ok", Node::Int(1))])))],
        );
        assert_changes(&old, &new, REPORT_MODE, &[("meta.a.b", None)]);
    }

    #[test]
    fn dotted_key_in_nested_subdict_replaces_subdict_only() {
        let old = map(vec![(
            "outer",
            map(vec![
                ("sub", map(vec![("a.b", Node::Int(1))])),
                ("plain", Node::Int(10)),
            ]),
        )]);
        let new = map(vec![(
            "outer",
            map(vec![
                ("sub", map(vec![("a.b", Node::Int(2))])),
                ("plain", Node::Int(10)),
            ]),
        )]);

        assert_changes(
            &old,
            &new,
            WRITE_MODE,
            &[("outer.sub", Some(map(vec![("a.b", Node::Int(2))])))],
        );
        assert_changes(
            &old,
            &new,
            REPORT_MODE,
            &[("outer.sub.a.b", Some(Node::Int(2)))],
        );
    }

    #[test]
    fn nested_map_under_dotted_key_replaces_parent_map() {
        let old = map(vec![(
            "meta",
            map(vec![("a.b", map(vec![("x", Node::Int(1))]))]),
        )]);
        let new = map(vec![(
            "meta",
            map(vec![("a.b", map(vec![("x", Node::Int(2))]))]),
        )]);

        assert_changes(
            &old,
            &new,
            WRITE_MODE,
            &[(
                "meta",
                Some(map(vec![("a.b", map(vec![("x", Node::Int(2))]))])),
            )],
        );
        assert_changes(
            &old,
            &new,
            REPORT_MODE,
            &[("meta.a.b.x", Some(Node::Int(2)))],
        );
    }

    #[test]
    fn dollar_prefixed_key_modified_added_and_removed_replaces_parent_map() {
        let old = map(vec![("meta", map(vec![("$tag", Node::Int(1))]))]);
        let new = map(vec![("meta", map(vec![("$tag", Node::Int(2))]))]);

        assert_changes(
            &old,
            &new,
            WRITE_MODE,
            &[("meta", Some(map(vec![("$tag", Node::Int(2))])))],
        );
        assert_changes(
            &old,
            &new,
            REPORT_MODE,
            &[("meta.$tag", Some(Node::Int(2)))],
        );

        let empty = map(vec![("meta", map(vec![]))]);
        let added = map(vec![("meta", map(vec![("$tag", Node::Int(1))]))]);
        assert_changes(
            &empty,
            &added,
            WRITE_MODE,
            &[("meta", Some(map(vec![("$tag", Node::Int(1))])))],
        );
        assert_changes(
            &empty,
            &added,
            REPORT_MODE,
            &[("meta.$tag", Some(Node::Int(1)))],
        );

        let with_dollar = map(vec![(
            "meta",
            map(vec![("$tag", Node::Int(1)), ("ok", Node::Int(2))]),
        )]);
        let removed = map(vec![("meta", map(vec![("ok", Node::Int(2))]))]);
        assert_changes(
            &with_dollar,
            &removed,
            WRITE_MODE,
            &[("meta", Some(map(vec![("ok", Node::Int(2))])))],
        );
        assert_changes(&with_dollar, &removed, REPORT_MODE, &[("meta.$tag", None)]);
    }

    #[test]
    fn unchanged_map_with_dotted_key_emits_no_change_for_it() {
        let old = map(vec![
            ("meta", map(vec![("a.b", Node::Int(1))])),
            ("count", Node::Int(1)),
        ]);
        let new = map(vec![
            ("meta", map(vec![("a.b", Node::Int(1))])),
            ("count", Node::Int(2)),
        ]);

        assert_changes(&old, &new, WRITE_MODE, &[("count", Some(Node::Int(2)))]);
        assert_changes(&old, &new, REPORT_MODE, &[("count", Some(Node::Int(2)))]);
    }

    #[test]
    fn top_level_dotted_key_does_not_descend_into_corrupt_path() {
        let old = map(vec![("a.b", map(vec![("x", Node::Int(1))]))]);
        let new = map(vec![("a.b", map(vec![("x", Node::Int(2))]))]);

        assert_changes(
            &old,
            &new,
            WRITE_MODE,
            &[("a.b", Some(map(vec![("x", Node::Int(2))])))],
        );
        assert_changes(&old, &new, REPORT_MODE, &[("a.b.x", Some(Node::Int(2)))]);
    }

    #[test]
    fn normal_nested_keys_still_emit_dotted_paths() {
        let old = map(vec![(
            "meta",
            map(vec![("plain", Node::Int(1)), ("other", Node::Int(2))]),
        )]);
        let new = map(vec![(
            "meta",
            map(vec![("plain", Node::Int(3)), ("other", Node::Int(2))]),
        )]);

        assert_changes(
            &old,
            &new,
            WRITE_MODE,
            &[("meta.plain", Some(Node::Int(3)))],
        );
        assert_changes(
            &old,
            &new,
            REPORT_MODE,
            &[("meta.plain", Some(Node::Int(3)))],
        );
    }

    #[test]
    fn diff_preserves_int64_when_map_is_emitted_whole_after_key_drop() {
        pyo3::prepare_freethreaded_python();
        Python::with_gil(|py| {
            use crate::node::{node_from_py, node_to_py};
            use crate::shared::Errors;
            use pyo3::types::PyDict;

            let int64_cls = py
                .eval(c"type('Int64', (int,), {})", None, None)
                .expect("define int subclass");
            let errs = Errors::new(None, None);

            let old_inner = PyDict::new(py);
            old_inner
                .set_item("n", int64_cls.call1((5_i64,)).expect("Int64(5)"))
                .expect("set n");
            old_inner.set_item("m", 1_i64).expect("set m");
            let old_root = PyDict::new(py);
            old_root.set_item("data", old_inner).expect("set data");

            let new_inner = PyDict::new(py);
            new_inner
                .set_item("n", int64_cls.call1((5_i64,)).expect("Int64(5)"))
                .expect("set n");
            let new_root = PyDict::new(py);
            new_root.set_item("data", new_inner).expect("set data");

            let old_node = node_from_py(py, old_root.as_any(), &errs).expect("old_node");
            let new_node = node_from_py(py, new_root.as_any(), &errs).expect("new_node");

            let emitted = changes(py, &old_node, &new_node, WRITE_MODE);
            assert_eq!(emitted.len(), 1);
            assert_eq!(emitted[0].0, "data");
            let data_py = node_to_py(py, emitted[0].1.expect("Some(node)")).expect("node_to_py");
            let data_dict = data_py.downcast::<PyDict>().expect("dict");
            let n_val = data_dict
                .get_item("n")
                .expect("get_item")
                .expect("key n");
            assert!(
                n_val.get_type().is(&int64_cls),
                "expected bson.Int64 in emitted map, got {:?}",
                n_val.get_type()
            );
            assert_eq!(n_val.extract::<i64>().expect("i64"), 5);
        });
    }

    #[test]
    fn diff_detects_change_between_plain_int_and_int64() {
        pyo3::prepare_freethreaded_python();
        Python::with_gil(|py| {
            use crate::node::{node_from_py, node_to_py};
            use crate::shared::Errors;
            use pyo3::types::{PyDict, PyInt};

            let int64_cls = py
                .eval(c"type('Int64', (int,), {})", None, None)
                .expect("define int subclass");
            let errs = Errors::new(None, None);

            let plain_root = PyDict::new(py);
            plain_root.set_item("n", 5_i64).expect("set n");
            let int64_root = PyDict::new(py);
            int64_root
                .set_item("n", int64_cls.call1((5_i64,)).expect("Int64(5)"))
                .expect("set n");

            let plain_node = node_from_py(py, plain_root.as_any(), &errs).expect("plain_node");
            let int64_node = node_from_py(py, int64_root.as_any(), &errs).expect("int64_node");

            let to_int64 = changes(py, &plain_node, &int64_node, WRITE_MODE);
            assert_eq!(to_int64.len(), 1);
            assert_eq!(to_int64[0].0, "n");
            let val = node_to_py(py, to_int64[0].1.expect("Some")).expect("to_py");
            assert!(val.get_type().is(&int64_cls));

            let to_plain = changes(py, &int64_node, &plain_node, WRITE_MODE);
            assert_eq!(to_plain.len(), 1);
            assert_eq!(to_plain[0].0, "n");
            let val2 = node_to_py(py, to_plain[0].1.expect("Some")).expect("to_py");
            assert!(val2.is_exact_instance_of::<PyInt>());

            let same_int64 = changes(py, &int64_node, &int64_node, WRITE_MODE);
            assert!(same_int64.is_empty());
        });
    }
}
