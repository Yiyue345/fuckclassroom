use crate::state::{
    build_mock_jwt, AsyncOperation, MockWorld, SharedState, MOCK_STUDENT_CODE, MOCK_STUDENT_ID,
    MOCK_STUDENT_NAME,
};
use crate::{html_response, json_response, redirect_response, HttpResponse};
use http::StatusCode;
use serde_json::{json, Value};
use std::collections::HashMap;
use url::form_urlencoded;

fn parse_query_multi(query: &str) -> HashMap<String, Vec<String>> {
    let mut map: HashMap<String, Vec<String>> = HashMap::new();
    for (k, v) in form_urlencoded::parse(query.as_bytes()) {
        map.entry(k.into_owned()).or_default().push(v.into_owned());
    }
    map
}

fn first_param<'a>(params: &'a HashMap<String, Vec<String>>, key: &str) -> Option<&'a str> {
    params
        .get(key)
        .and_then(|values| values.first())
        .map(|s| s.as_str())
        .filter(|s| !s.is_empty())
}

fn check_auth_expired(world: &MockWorld) -> Option<HttpResponse> {
    if world.config.force_auth_expired {
        Some(json_response(
            StatusCode::UNAUTHORIZED,
            &json!({ "status": 401, "code": 401, "message": "模拟会话已过期，请重新登录" }),
        ))
    } else {
        None
    }
}

pub fn handle_academic_home(state: &SharedState) -> HttpResponse {
    let world = state.read().expect("mock state lock");
    if world.config.force_auth_expired {
        return html_response(
            StatusCode::OK,
            "<html><head><title>统一身份认证</title></head><body>authserver/login cas/login</body></html>",
            None,
        );
    }
    let html = format!(
        r#"<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>桂林电子科技大学本科教务系统 (开发模拟源)</title></head>
<body>
  <h1>本科教务首页 - 开发模拟源</h1>
  <p>主机标识: bkjwtest.guet.edu.cn | 路径: /student/home</p>
  <p>当前模拟学生: {MOCK_STUDENT_NAME} ({MOCK_STUDENT_CODE})</p>
</body>
</html>"#
    );
    html_response(
        StatusCode::OK,
        &html,
        Some("SESSION=fc-mock-academic-session; Path=/; HttpOnly; SameSite=Lax"),
    )
}

pub fn handle_academic_login(state: &SharedState) -> HttpResponse {
    let mut world = state.write().expect("mock state lock");
    world.config.force_auth_expired = false;
    drop(world);
    redirect_response(
        "/student/home",
        Some("SESSION=fc-mock-academic-session; Path=/; HttpOnly; SameSite=Lax"),
    )
}

pub fn handle_course_select_entry(state: &SharedState) -> HttpResponse {
    let world = state.read().expect("mock state lock");
    if let Some(resp) = check_auth_expired(&world) {
        return resp;
    }
    let jwt = build_mock_jwt(&MOCK_STUDENT_ID.to_string(), 7200);
    let html = format!(
        r#"<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>本科选课入口 (开发模拟源)</title></head>
<body>
  <script>
    window.__COURSE_SELECT_URL__ = "https://bkjwtest.guet.edu.cn/course-selection/?token={jwt}";
  </script>
</body>
</html>"#
    );
    html_response(StatusCode::OK, &html, None)
}

pub fn handle_selection_api(
    state: &SharedState,
    method: &str,
    subpath: &str,
    query: &str,
    body: &[u8],
) -> Option<HttpResponse> {
    let segments: Vec<&str> = subpath
        .trim_start_matches('/')
        .split('/')
        .filter(|s| !s.is_empty())
        .collect();

    {
        let world = state.read().expect("mock state lock");
        if let Some(resp) = check_auth_expired(&world) {
            return Some(resp);
        }
    }

    match (method, segments.as_slice()) {
        ("GET", ["students"]) => {
            Some(json_response(
                StatusCode::OK,
                &json!({
                    "result": false,
                    "message": Value::Null,
                    "data": [{
                        "id": MOCK_STUDENT_ID,
                        "code": MOCK_STUDENT_CODE,
                        "nameZh": MOCK_STUDENT_NAME,
                        "grade": "2024"
                    }]
                }),
            ))
        }
        ("GET", ["open-turns", _student_id]) => {
            let world = state.read().expect("mock state lock");
            let data: Vec<Value> = world
                .turns
                .iter()
                .map(|turn| {
                    json!({
                        "id": turn.id,
                        "name": turn.name,
                        "allowEnter": turn.allow_enter,
                        "openDateTimeRange": {
                            "startDateTime": turn.start_str(),
                            "endDateTime": turn.end_str()
                        }
                    })
                })
                .collect();
            Some(json_response(StatusCode::OK, &json!({ "result": false, "data": data })))
        }
        ("GET", ["query-condition", turn_id_str]) => {
            let turn_id = turn_id_str.parse::<i64>().unwrap_or(9101);
            let world = state.read().expect("mock state lock");
            let (sem_id, sem_name) = world
                .turns
                .iter()
                .find(|t| t.id == turn_id)
                .map(|t| (t.semester_id, t.semester_name.clone()))
                .unwrap_or((321, "2026-2027学年第二学期".into()));
            Some(json_response(
                StatusCode::OK,
                &json!({
                    "result": false,
                    "data": {
                        "semesterId": sem_id,
                        "semester": {
                            "id": sem_id,
                            "nameZh": sem_name
                        }
                    }
                }),
            ))
        }
        ("GET", ["selected-lessons", turn_id_str, _student_id]) => {
            let turn_id = turn_id_str.parse::<i64>().unwrap_or(9101);
            let world = state.read().expect("mock state lock");
            let selected_ids = world.selected_by_turn.get(&turn_id);
            let data: Vec<Value> = world
                .lessons
                .values()
                .filter(|lesson| selected_ids.is_some_and(|set| set.contains(&lesson.id)))
                .map(|lesson| lesson.to_selection_json())
                .collect();
            Some(json_response(StatusCode::OK, &json!({ "result": false, "data": data })))
        }
        ("GET", ["major-plan", _turn_id, _student_id]) => {
            let world = state.read().expect("mock state lock");
            let mut seen = std::collections::HashSet::new();
            let mut plan_courses = Vec::new();
            for lesson in world.lessons.values() {
                if lesson.in_major_plan && seen.insert(lesson.course_id) {
                    plan_courses.push(json!({
                        "id": lesson.course_id,
                        "code": lesson.course_code,
                        "nameZh": lesson.course_name,
                        "credits": lesson.credits
                    }));
                }
            }
            Some(json_response(
                StatusCode::OK,
                &json!({
                    "result": false,
                    "data": {
                        "planCourses": plan_courses
                    }
                }),
            ))
        }
        ("GET", ["repaired-courses", _turn_id, _student_id]) => {
            let world = state.read().expect("mock state lock");
            let data: Vec<Value> = world
                .lessons
                .values()
                .filter(|lesson| lesson.in_retake)
                .map(|lesson| lesson.to_selection_json())
                .collect();
            Some(json_response(StatusCode::OK, &json!({ "result": false, "data": data })))
        }
        ("POST", ["query-lesson", _student_id, _turn_id]) => {
            let world = state.read().expect("mock state lock");
            let lessons: Vec<Value> = world
                .lessons
                .values()
                .filter(|lesson| lesson.in_selection_turn)
                .map(|lesson| lesson.to_selection_json())
                .collect();
            let total = lessons.len();
            Some(json_response(
                StatusCode::OK,
                &json!({
                    "result": false,
                    "data": {
                        "lessons": lessons,
                        "total": total
                    }
                }),
            ))
        }
        ("GET", ["std-count"]) => {
            let params = parse_query_multi(query);
            let world = state.read().expect("mock state lock");
            let mut counts = serde_json::Map::new();
            if let Some(raw_ids) = first_param(&params, "lessonIds") {
                for raw in raw_ids.split(',') {
                    if let Ok(id) = raw.trim().parse::<i64>() {
                        if let Some(lesson) = world.lessons.get(&id) {
                            counts.insert(id.to_string(), json!(lesson.std_count));
                        }
                    }
                }
            }
            Some(json_response(StatusCode::OK, &json!({ "result": false, "data": counts })))
        }
        ("POST", ["add-predicate"]) => Some(handle_predicate(state, body, false)),
        ("POST", ["drop-predicate"]) => Some(handle_predicate(state, body, true)),
        ("GET", ["predicate-response", _student_id, request_id]) => {
            Some(handle_poll_operation(state, request_id, true))
        }
        ("POST", ["add-request"]) => Some(handle_add_drop_request(state, body, false)),
        ("POST", ["drop-request"]) => Some(handle_add_drop_request(state, body, true)),
        ("GET", ["add-drop-response", _student_id, request_id]) => {
            Some(handle_poll_operation(state, request_id, false))
        }
        _ => None,
    }
}

fn extract_lesson_id_from_body(body: &Value, is_drop: bool) -> Option<i64> {
    if is_drop {
        body.get("lessonAssocSet")
            .or_else(|| body.get("lessonAssocs"))
            .and_then(|v| v.as_array())
            .and_then(|arr| arr.first())
            .and_then(|v| v.as_i64())
    } else {
        body.get("requestMiddleDtos")
            .and_then(|v| v.as_array())
            .and_then(|arr| arr.first())
            .and_then(|item| item.get("lessonAssoc"))
            .and_then(|v| v.as_i64())
    }
}

fn handle_predicate(state: &SharedState, raw_body: &[u8], is_drop: bool) -> HttpResponse {
    let body: Value = serde_json::from_slice(raw_body).unwrap_or_else(|_| json!({}));
    let turn_id = body
        .get("courseSelectTurnAssoc")
        .and_then(|v| v.as_i64())
        .unwrap_or(9101);
    let lesson_id = extract_lesson_id_from_body(&body, is_drop);

    let mut world = state.write().expect("mock state lock");
    let op_id = world.alloc_op_id("pred");
    let pending = world.config.predicate_pending_polls;

    let response_data = match lesson_id {
        None => json!({ "success": false, "message": "请求缺少教学班编号" }),
        Some(id) => {
            if !is_drop {
                let turn_open = world
                    .turns
                    .iter()
                    .find(|t| t.id == turn_id)
                    .is_some_and(|t| t.is_currently_open());
                if !turn_open {
                    json!({ "success": false, "message": "当前选课批次尚未开放或已结束" })
                } else if let Some(lesson) = world.lessons.get(&id) {
                    if let Some(code) = &lesson.predicate_confirm_code {
                        let mut result_map = serde_json::Map::new();
                        result_map.insert(id.to_string(), json!(code));
                        json!({ "success": true, "result": result_map })
                    } else {
                        json!({ "success": true, "result": {} })
                    }
                } else {
                    json!({ "success": false, "message": "未找到对应的教学班" })
                }
            } else {
                json!({ "success": true, "result": {} })
            }
        }
    };

    world.predicate_ops.insert(
        op_id.clone(),
        AsyncOperation {
            remaining_pending: pending,
            response_data,
        },
    );
    json_response(StatusCode::OK, &json!({ "result": false, "data": op_id }))
}

fn handle_add_drop_request(state: &SharedState, raw_body: &[u8], is_drop: bool) -> HttpResponse {
    let body: Value = serde_json::from_slice(raw_body).unwrap_or_else(|_| json!({}));
    let turn_id = body
        .get("courseSelectTurnAssoc")
        .and_then(|v| v.as_i64())
        .unwrap_or(9101);
    let lesson_id = extract_lesson_id_from_body(&body, is_drop);

    let mut world = state.write().expect("mock state lock");
    let op_id = world.alloc_op_id("act");

    let response_data = match lesson_id {
        None => json!({ "success": false, "message": "请求缺少教学班编号" }),
        Some(id) => {
            let turn_open = world
                .turns
                .iter()
                .find(|t| t.id == turn_id)
                .is_some_and(|t| t.is_currently_open());
            if !turn_open {
                json!({ "success": false, "message": "当前选课批次尚未开放或已结束" })
            } else if is_drop {
                let already_selected = world
                    .selected_by_turn
                    .get(&turn_id)
                    .is_some_and(|set| set.contains(&id));
                if !already_selected {
                    json!({ "success": false, "message": "课程不在当前已选列表中" })
                } else {
                    if let Some(set) = world.selected_by_turn.get_mut(&turn_id) {
                        set.remove(&id);
                    }
                    if let Some(lesson) = world.lessons.get_mut(&id) {
                        lesson.std_count = (lesson.std_count - 1).max(0);
                    }
                    json!({ "success": true, "message": "退课成功（开发模拟源）" })
                }
            } else {
                let already_selected = world
                    .selected_by_turn
                    .get(&turn_id)
                    .is_some_and(|set| set.contains(&id));
                if already_selected {
                    json!({ "success": false, "message": "课程已经选中" })
                } else {
                    let lesson_snapshot = world.lessons.get(&id).cloned();
                    match lesson_snapshot {
                        None => json!({ "success": false, "message": "课程当前不可选" }),
                        Some(lesson) => {
                            if lesson.limit_count > 0 && lesson.std_count >= lesson.limit_count {
                                json!({
                                    "success": false,
                                    "message": format!("课程容量已满（{}/{}）", lesson.std_count, lesson.limit_count)
                                })
                            } else {
                                // Check time conflict against currently selected lessons in this turn
                                let conflict = lesson.conflict_slot_key.as_ref().and_then(|key| {
                                    world.selected_by_turn.get(&turn_id).and_then(|selected| {
                                        selected.iter().find_map(|sel_id| {
                                            world.lessons.get(sel_id).and_then(|other| {
                                                if other.conflict_slot_key.as_deref() == Some(key.as_str()) {
                                                    Some(other.course_name.clone())
                                                } else {
                                                    None
                                                }
                                            })
                                        })
                                    })
                                });
                                if let Some(other_name) = conflict {
                                    json!({
                                        "success": false,
                                        "message": format!("上课时间冲突：与已选课程《{other_name}》时间重叠")
                                    })
                                } else {
                                    world.selected_by_turn.entry(turn_id).or_default().insert(id);
                                    if let Some(target) = world.lessons.get_mut(&id) {
                                        target.std_count += 1;
                                    }
                                    json!({ "success": true, "message": "选课成功（开发模拟源）" })
                                }
                            }
                        }
                    }
                }
            }
        }
    };

    world.action_ops.insert(
        op_id.clone(),
        AsyncOperation {
            remaining_pending: 0,
            response_data,
        },
    );
    json_response(StatusCode::OK, &json!({ "result": false, "data": op_id }))
}

fn handle_poll_operation(state: &SharedState, op_id: &str, is_predicate: bool) -> HttpResponse {
    let mut world = state.write().expect("mock state lock");
    let map = if is_predicate {
        &mut world.predicate_ops
    } else {
        &mut world.action_ops
    };
    if let Some(op) = map.get_mut(op_id) {
        if op.remaining_pending > 0 {
            op.remaining_pending -= 1;
            return json_response(StatusCode::OK, &json!({ "result": false, "data": {} }));
        }
        let data = op.response_data.clone();
        return json_response(StatusCode::OK, &json!({ "result": false, "data": data }));
    }
    json_response(
        StatusCode::OK,
        &json!({ "result": false, "data": { "success": false, "message": "未找到对应的异步操作记录" } }),
    )
}

// ============================================================================
// Whole-School Course Catalog endpoints (/student/for-std/lesson-search, etc.)
// ============================================================================

pub fn handle_catalog_entry() -> HttpResponse {
    redirect_response(&format!("/student/for-std/lesson-search/index/{MOCK_STUDENT_ID}"), None)
}

pub fn handle_catalog_index_page(state: &SharedState) -> HttpResponse {
    let world = state.read().expect("mock state lock");
    if let Some(resp) = check_auth_expired(&world) {
        return resp;
    }
    let dept_options: String = world
        .departments
        .iter()
        .map(|d| format!(r#"<option value="{}">{} · {}</option>"#, d.id, d.code, d.name))
        .collect::<Vec<_>>()
        .join("\n");

    let html = format!(
        r#"<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>全校开课查询 (开发模拟源)</title></head>
<body>
  <select id="semester">
    <option value="321" selected>2026-2027学年第二学期</option>
    <option value="320">2026-2027学年第一学期</option>
  </select>
  <select id="openDepartmentAssoc">
    <option value="">全部</option>
    {dept_options}
  </select>
  <select id="campusAssoc">
    <option value="">全部</option>
    <option value="1">花江校区</option>
    <option value="2">金鸡岭校区</option>
  </select>
  <select id="courseTypeAssoc">
    <option value="">全部</option>
    <option value="1">学科基础</option>
    <option value="2">集中实践</option>
    <option value="3">专业限选</option>
    <option value="4">专业任选</option>
    <option value="5">通识选修</option>
  </select>
  <select id="examModeAssoc">
    <option value="">全部</option>
    <option value="1">考试</option>
    <option value="2">考查</option>
  </select>
  <select id="compulsorys">
    <option value="">全部</option>
    <option value="COMPULSORY">必修</option>
    <option value="ELECTIVE">选修</option>
  </select>
  <select id="grade">
    <option value="">全部</option>
    <option value="2024">2024</option>
    <option value="2023">2023</option>
    <option value="2022">2022</option>
  </select>
  <select id="weekIndexs">
    <option value="">全部</option>
    <option value="1">星期一</option>
    <option value="2">星期二</option>
    <option value="3">星期三</option>
    <option value="4">星期四</option>
    <option value="5">星期五</option>
    <option value="6">星期六</option>
    <option value="7">星期日</option>
  </select>
  <select id="courseIndexs">
    <option value="">全部</option>
    <option value="1">第1节</option>
    <option value="2">第2节</option>
    <option value="3">第3节</option>
    <option value="4">第4节</option>
    <option value="5">第5节</option>
    <option value="6">第6节</option>
    <option value="7">第7节</option>
    <option value="8">第8节</option>
    <option value="9">第9节</option>
    <option value="10">第10节</option>
  </select>
</body>
</html>"#
    );
    html_response(StatusCode::OK, &html, None)
}

pub fn handle_catalog_departments(state: &SharedState) -> HttpResponse {
    let world = state.read().expect("mock state lock");
    if let Some(resp) = check_auth_expired(&world) {
        return resp;
    }
    let rows: Vec<Value> = world
        .departments
        .iter()
        .map(|d| json!({ "id": d.id, "code": d.code, "name": d.name, "nameZh": d.name }))
        .collect();
    json_response(StatusCode::OK, &Value::Array(rows))
}

pub fn handle_catalog_teachers(state: &SharedState, query: &str) -> HttpResponse {
    let world = state.read().expect("mock state lock");
    if let Some(resp) = check_auth_expired(&world) {
        return resp;
    }
    let params = parse_query_multi(query);
    let term = first_param(&params, "term").unwrap_or("").to_lowercase();
    let rows: Vec<Value> = world
        .teachers
        .iter()
        .filter(|t| {
            term.is_empty()
                || t.name.to_lowercase().contains(&term)
                || t.code.to_lowercase().contains(&term)
        })
        .map(|t| {
            json!({
                "id": t.id,
                "code": t.code,
                "person": { "nameZh": t.name },
                "department": { "id": t.department_id, "nameZh": t.department_name }
            })
        })
        .collect();
    json_response(StatusCode::OK, &Value::Array(rows))
}

pub fn handle_catalog_search(
    state: &SharedState,
    semester_id_str: &str,
    query: &str,
) -> HttpResponse {
    let world = state.read().expect("mock state lock");
    if let Some(resp) = check_auth_expired(&world) {
        return resp;
    }
    let semester_id = semester_id_str.parse::<i64>().unwrap_or(321);
    let params = parse_query_multi(query);

    let (page, page_size) = first_param(&params, "queryPage__")
        .and_then(|raw| raw.split_once(','))
        .map(|(p, ps)| (p.parse::<usize>().unwrap_or(1).max(1), ps.parse::<usize>().unwrap_or(50).clamp(1, 200)))
        .unwrap_or((1, 50));

    let course_code_like = first_param(&params, "courseCodeLike").map(|s| s.to_lowercase());
    let course_name_like = first_param(&params, "courseNameZhLike").map(|s| s.to_lowercase());
    let code_like = first_param(&params, "codeLike").map(|s| s.to_lowercase());
    let name_like = first_param(&params, "nameZhLike").map(|s| s.to_lowercase());
    let room_like = first_param(&params, "roomNameLike").map(|s| s.to_lowercase());
    let teacher_id = first_param(&params, "teacherAssoc").and_then(|s| s.parse::<i64>().ok());
    let dept_id = first_param(&params, "openDepartmentAssocs").and_then(|s| s.parse::<i64>().ok());
    let campus_id = first_param(&params, "campusAssoc").and_then(|s| s.parse::<i64>().ok());
    let course_type_id = first_param(&params, "courseTypeAssoc").and_then(|s| s.parse::<i64>().ok());
    let exam_mode_id = first_param(&params, "examModeAssoc").and_then(|s| s.parse::<i64>().ok());
    let grade = first_param(&params, "grades").and_then(|s| s.parse::<i64>().ok());
    let week_gte = first_param(&params, "scheduleWeekGte").and_then(|s| s.parse::<i64>().ok());
    let week_lte = first_param(&params, "scheduleWeekLte").and_then(|s| s.parse::<i64>().ok());
    let weekday = first_param(&params, "weekIndexs").and_then(|s| s.parse::<i64>().ok());
    let limit_gte = first_param(&params, "limitCountGte").and_then(|s| s.parse::<i64>().ok());
    let limit_lte = first_param(&params, "limitCountLte").and_then(|s| s.parse::<i64>().ok());
    let std_gte = first_param(&params, "stdCountGte").and_then(|s| s.parse::<i64>().ok());
    let std_lte = first_param(&params, "stdCountLte").and_then(|s| s.parse::<i64>().ok());
    let credits_gte = first_param(&params, "creditsGte").and_then(|s| s.parse::<f64>().ok());
    let credits_lte = first_param(&params, "creditsLte").and_then(|s| s.parse::<f64>().ok());
    let compulsory = first_param(&params, "compulsory");
    let periods: Vec<i64> = params
        .get("courseIndexs")
        .map(|vals| vals.iter().filter_map(|v| v.parse::<i64>().ok()).collect())
        .unwrap_or_default();

    let filtered: Vec<&crate::state::MockLesson> = world
        .lessons
        .values()
        .filter(|l| l.semester_id == semester_id)
        .filter(|l| course_code_like.as_ref().is_none_or(|q| l.course_code.to_lowercase().contains(q)))
        .filter(|l| course_name_like.as_ref().is_none_or(|q| l.course_name.to_lowercase().contains(q)))
        .filter(|l| code_like.as_ref().is_none_or(|q| l.code.to_lowercase().contains(q)))
        .filter(|l| name_like.as_ref().is_none_or(|q| l.name_zh.to_lowercase().contains(q)))
        .filter(|l| room_like.as_ref().is_none_or(|q| l.room.to_lowercase().contains(q)))
        .filter(|l| teacher_id.is_none_or(|tid| l.teachers.iter().any(|(id, _)| *id == tid)))
        .filter(|l| dept_id.is_none_or(|did| l.department_id == did))
        .filter(|l| campus_id.is_none_or(|cid| l.campus_id == cid))
        .filter(|l| course_type_id.is_none_or(|ct| l.course_type_id == ct))
        .filter(|l| exam_mode_id.is_none_or(|em| l.exam_mode_id == em))
        .filter(|l| grade.is_none_or(|g| l.grade == g))
        .filter(|l| week_gte.is_none_or(|w| l.week_end >= w))
        .filter(|l| week_lte.is_none_or(|w| l.week_start <= w))
        .filter(|l| weekday.is_none_or(|wd| l.weekdays.contains(&wd)))
        .filter(|l| limit_gte.is_none_or(|v| l.limit_count >= v))
        .filter(|l| limit_lte.is_none_or(|v| l.limit_count <= v))
        .filter(|l| std_gte.is_none_or(|v| l.std_count >= v))
        .filter(|l| std_lte.is_none_or(|v| l.std_count <= v))
        .filter(|l| credits_gte.is_none_or(|v| l.credits >= v))
        .filter(|l| credits_lte.is_none_or(|v| l.credits <= v))
        .filter(|l| compulsory.is_none_or(|c| l.compulsory == c))
        .filter(|l| periods.is_empty() || periods.iter().any(|p| l.periods.contains(p)))
        .collect();

    let total_rows = filtered.len();
    let total_pages = if total_rows == 0 {
        0
    } else {
        total_rows.div_ceil(page_size)
    };
    let start = (page - 1).saturating_mul(page_size);
    let page_items: Vec<Value> = filtered
        .into_iter()
        .skip(start)
        .take(page_size)
        .map(|l| l.to_catalog_json())
        .collect();

    json_response(
        StatusCode::OK,
        &json!({
            "data": page_items,
            "_page_": {
                "currentPage": page,
                "rowsPerPage": page_size,
                "totalRows": total_rows,
                "totalPages": total_pages
            }
        }),
    )
}
