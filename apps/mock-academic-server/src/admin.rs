use crate::state::{LabCourseMode, MockWorld, SharedState};
use crate::{json_response, HttpResponse};
use http::StatusCode;
use serde::Deserialize;
use serde_json::{json, Value};

#[derive(Deserialize)]
struct CapacityPatch {
    selected_count: Option<i64>,
    max_count: Option<i64>,
}

#[derive(Deserialize)]
struct LabGroupCapacityPatch {
    select_count: Option<i64>,
    max_count: Option<i64>,
}

#[derive(Deserialize)]
struct LabSlotFlagsPatch {
    is_full: Option<bool>,
    is_ending: Option<bool>,
    not_begin: Option<bool>,
    is_conflict: Option<bool>,
    is_theory_conflict: Option<bool>,
}

#[derive(Deserialize)]
struct ConfigPatch {
    latency_ms: Option<u64>,
    force_auth_expired: Option<bool>,
    predicate_pending_polls: Option<u32>,
}

pub fn handle_admin(
    state: &SharedState,
    method: &str,
    subpath: &str,
    body: &[u8],
) -> Option<HttpResponse> {
    let segments: Vec<&str> = subpath
        .trim_start_matches('/')
        .split('/')
        .filter(|s| !s.is_empty())
        .collect();

    match (method, segments.as_slice()) {
        ("GET", ["health"]) => Some(json_response(
            StatusCode::OK,
            &json!({
                "ok": true,
                "service": "fc-mock-academic-server",
                "version": env!("CARGO_PKG_VERSION")
            }),
        )),
        ("GET", ["state"]) => {
            let world = state.read().expect("mock state lock");
            let selected_by_turn: serde_json::Map<String, Value> = world
                .selected_by_turn
                .iter()
                .map(|(turn_id, ids)| {
                    let mut list: Vec<i64> = ids.iter().copied().collect();
                    list.sort();
                    (turn_id.to_string(), json!(list))
                })
                .collect();

            let featured_lessons: Vec<Value> = world
                .lessons
                .values()
                .filter(|l| l.id >= 900101 && l.id <= 900111)
                .map(|l| {
                    json!({
                        "lesson_id": l.id,
                        "course_name": l.course_name,
                        "lesson_name": l.name_zh,
                        "selected_count": l.std_count,
                        "max_count": l.limit_count,
                        "is_full": l.limit_count > 0 && l.std_count >= l.limit_count
                    })
                })
                .collect();

            let lab_groups: Vec<Value> = world
                .lab_courses
                .iter()
                .flat_map(|c| match &c.mode {
                    LabCourseMode::Groups(groups) => groups
                        .iter()
                        .map(|g| {
                            json!({
                                "task_id": c.id,
                                "course_name": c.course_name,
                                "group_id": g.id,
                                "name": g.name,
                                "has_select": g.has_select,
                                "select_count": g.select_count,
                                "max_count": g.max_count
                            })
                        })
                        .collect::<Vec<_>>(),
                    LabCourseMode::Subjects(_) => Vec::new(),
                })
                .collect();

            Some(json_response(
                StatusCode::OK,
                &json!({
                    "ok": true,
                    "config": world.config,
                    "selected_by_turn": selected_by_turn,
                    "total_lessons": world.lessons.len(),
                    "featured_lessons": featured_lessons,
                    "lab_groups": lab_groups
                }),
            ))
        }
        ("POST", ["reset"]) => {
            let mut world = state.write().expect("mock state lock");
            *world = MockWorld::seed();
            Some(json_response(
                StatusCode::OK,
                &json!({ "ok": true, "message": "模拟教务数据已重置为初始状态" }),
            ))
        }
        ("POST", ["config"]) => {
            let Ok(patch) = serde_json::from_slice::<ConfigPatch>(body) else {
                return Some(json_response(
                    StatusCode::BAD_REQUEST,
                    &json!({ "ok": false, "detail": "Invalid JSON body" }),
                ));
            };
            let mut world = state.write().expect("mock state lock");
            if let Some(ms) = patch.latency_ms {
                world.config.latency_ms = ms.min(5_000);
            }
            if let Some(expired) = patch.force_auth_expired {
                world.config.force_auth_expired = expired;
            }
            if let Some(polls) = patch.predicate_pending_polls {
                world.config.predicate_pending_polls = polls.min(5);
            }
            Some(json_response(
                StatusCode::OK,
                &json!({ "ok": true, "config": world.config }),
            ))
        }
        ("POST", ["course", lesson_id_str, "capacity"]) => {
            let Ok(lesson_id) = lesson_id_str.parse::<i64>() else {
                return Some(json_response(
                    StatusCode::BAD_REQUEST,
                    &json!({ "ok": false, "detail": "Invalid lesson_id" }),
                ));
            };
            let Ok(patch) = serde_json::from_slice::<CapacityPatch>(body) else {
                return Some(json_response(
                    StatusCode::BAD_REQUEST,
                    &json!({ "ok": false, "detail": "Invalid JSON body" }),
                ));
            };
            let mut world = state.write().expect("mock state lock");
            let Some(lesson) = world.lessons.get_mut(&lesson_id) else {
                return Some(json_response(
                    StatusCode::NOT_FOUND,
                    &json!({ "ok": false, "detail": "Lesson not found" }),
                ));
            };
            if let Some(max_count) = patch.max_count {
                lesson.limit_count = max_count.max(1);
            }
            if let Some(selected_count) = patch.selected_count {
                lesson.std_count = selected_count.clamp(0, lesson.limit_count);
            }
            Some(json_response(
                StatusCode::OK,
                &json!({
                    "ok": true,
                    "lesson_id": lesson.id,
                    "selected_count": lesson.std_count,
                    "max_count": lesson.limit_count
                }),
            ))
        }
        ("POST", ["lab", "group", group_id, "capacity"]) => {
            let Ok(patch) = serde_json::from_slice::<LabGroupCapacityPatch>(body) else {
                return Some(json_response(
                    StatusCode::BAD_REQUEST,
                    &json!({ "ok": false, "detail": "Invalid JSON body" }),
                ));
            };
            let mut world = state.write().expect("mock state lock");
            for course in &mut world.lab_courses {
                if let LabCourseMode::Groups(groups) = &mut course.mode {
                    if let Some(group) = groups.iter_mut().find(|g| g.id == *group_id) {
                        if let Some(max_count) = patch.max_count {
                            group.max_count = max_count.max(1);
                        }
                        if let Some(select_count) = patch.select_count {
                            group.select_count = select_count.clamp(0, group.max_count);
                        }
                        return Some(json_response(
                            StatusCode::OK,
                            &json!({
                                "ok": true,
                                "group_id": group.id,
                                "select_count": group.select_count,
                                "max_count": group.max_count
                            }),
                        ));
                    }
                }
            }
            Some(json_response(
                StatusCode::NOT_FOUND,
                &json!({ "ok": false, "detail": "Lab group not found" }),
            ))
        }
        ("POST", ["lab", "slot", slot_id, "flags"]) => {
            let Ok(patch) = serde_json::from_slice::<LabSlotFlagsPatch>(body) else {
                return Some(json_response(
                    StatusCode::BAD_REQUEST,
                    &json!({ "ok": false, "detail": "Invalid JSON body" }),
                ));
            };
            let mut world = state.write().expect("mock state lock");
            for course in &mut world.lab_courses {
                if let LabCourseMode::Subjects(cats) = &mut course.mode {
                    for cat in cats {
                        for subject in &mut cat.subjects {
                            if let Some(slot) = subject.slots.iter_mut().find(|s| s.slot_id == *slot_id) {
                                if let Some(v) = patch.is_full {
                                    slot.is_full = v;
                                }
                                if let Some(v) = patch.is_ending {
                                    slot.is_ending = v;
                                }
                                if let Some(v) = patch.not_begin {
                                    slot.not_begin = v;
                                }
                                if let Some(v) = patch.is_conflict {
                                    slot.is_conflict = v;
                                }
                                if let Some(v) = patch.is_theory_conflict {
                                    slot.is_theory_conflict = v;
                                }
                                return Some(json_response(
                                    StatusCode::OK,
                                    &json!({ "ok": true, "slot_id": slot.slot_id, "slot": slot.to_json() }),
                                ));
                            }
                        }
                    }
                }
            }
            Some(json_response(
                StatusCode::NOT_FOUND,
                &json!({ "ok": false, "detail": "Lab slot not found" }),
            ))
        }
        _ => None,
    }
}
