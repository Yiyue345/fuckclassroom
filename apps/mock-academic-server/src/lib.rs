pub mod admin;
pub mod course_selection;
pub mod lab_selection;
pub mod state;

use http::StatusCode;
use serde_json::{json, Value};
use state::{create_shared_state, SharedState};
use std::collections::HashMap;
use std::io;
use std::net::SocketAddr;
use std::time::Duration;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

const MAX_HEADER_BYTES: usize = 32 * 1024;
const MAX_BODY_BYTES: usize = 2 * 1024 * 1024;

#[derive(Debug, Clone)]
pub struct HttpResponse {
    pub status: StatusCode,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

impl HttpResponse {
    pub fn status(&self) -> StatusCode {
        self.status
    }

    pub fn into_bytes(self) -> Vec<u8> {
        let reason = self.status.canonical_reason().unwrap_or("OK");
        let mut out = format!("HTTP/1.1 {} {}\r\n", self.status.as_u16(), reason).into_bytes();
        for (k, v) in &self.headers {
            out.extend_from_slice(format!("{k}: {v}\r\n").as_bytes());
        }
        out.extend_from_slice(format!("Content-Length: {}\r\nConnection: close\r\n\r\n", self.body.len()).as_bytes());
        out.extend_from_slice(&self.body);
        out
    }
}

pub fn json_response(status: StatusCode, value: &Value) -> HttpResponse {
    let body = serde_json::to_vec(value).unwrap_or_else(|_| b"{}".to_vec());
    HttpResponse {
        status,
        headers: vec![
            ("Content-Type".into(), "application/json; charset=utf-8".into()),
            ("Cache-Control".into(), "no-store".into()),
        ],
        body,
    }
}

pub fn html_response(status: StatusCode, html: &str, set_cookie: Option<&str>) -> HttpResponse {
    let mut headers = vec![
        ("Content-Type".into(), "text/html; charset=utf-8".into()),
        ("Cache-Control".into(), "no-store".into()),
    ];
    if let Some(cookie) = set_cookie {
        headers.push(("Set-Cookie".into(), cookie.into()));
    }
    HttpResponse {
        status,
        headers,
        body: html.as_bytes().to_vec(),
    }
}

pub fn redirect_response(location: &str, set_cookie: Option<&str>) -> HttpResponse {
    let mut headers = vec![
        ("Location".into(), location.into()),
        ("Cache-Control".into(), "no-store".into()),
    ];
    if let Some(cookie) = set_cookie {
        headers.push(("Set-Cookie".into(), cookie.into()));
    }
    HttpResponse {
        status: StatusCode::FOUND,
        headers,
        body: Vec::new(),
    }
}

struct ParsedRequest {
    method: String,
    path: String,
    query: String,
    headers: HashMap<String, String>,
    body: Vec<u8>,
}

async fn read_http_request<R: AsyncRead + Unpin>(stream: &mut R) -> io::Result<ParsedRequest> {
    let mut buf = Vec::with_capacity(4096);
    let mut chunk = [0u8; 4096];
    let header_end = loop {
        let n = stream.read(&mut chunk).await?;
        if n == 0 {
            return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "empty request"));
        }
        buf.extend_from_slice(&chunk[..n]);
        if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            break pos;
        }
        if buf.len() > MAX_HEADER_BYTES {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "headers too large"));
        }
    };

    let header_str = std::str::from_utf8(&buf[..header_end])
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "invalid utf8 headers"))?;
    let mut lines = header_str.split("\r\n");
    let request_line = lines
        .next()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "missing request line"))?;
    let mut parts = request_line.split_whitespace();
    let method = parts
        .next()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "missing method"))?
        .to_uppercase();
    let target = parts
        .next()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "missing target"))?;

    let (path, query) = match target.split_once('?') {
        Some((p, q)) => (p.to_string(), q.to_string()),
        None => (target.to_string(), String::new()),
    };

    let mut headers = HashMap::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }

    let content_length = headers
        .get("content-length")
        .and_then(|v| v.parse::<usize>().ok())
        .unwrap_or(0);
    if content_length > MAX_BODY_BYTES {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "body too large"));
    }

    let mut body = buf.split_off(header_end + 4);
    if body.len() < content_length {
        let missing = content_length - body.len();
        let old_len = body.len();
        body.resize(old_len + missing, 0);
        stream.read_exact(&mut body[old_len..]).await?;
    } else if body.len() > content_length {
        body.truncate(content_length);
    }

    Ok(ParsedRequest {
        method,
        path,
        query,
        headers,
        body,
    })
}

pub fn dispatch(
    state: &SharedState,
    method: &str,
    path: &str,
    query: &str,
    body: &[u8],
    lab_token: Option<&str>,
) -> HttpResponse {
    if let Some(subpath) = path.strip_prefix("/__mock/") {
        if let Some(resp) = admin::handle_admin(state, method, subpath, body) {
            return resp;
        }
    }

    if let Some(subpath) = path.strip_prefix("/course-selection-api/api/v1/student/course-select/") {
        if let Some(resp) = course_selection::handle_selection_api(state, method, subpath, query, body) {
            return resp;
        }
    }

    if let Some(subpath) = path.strip_prefix("/guet-lab-system/") {
        if let Some(resp) = lab_selection::handle_lab_api(state, subpath, query, lab_token) {
            return resp;
        }
    }

    match (method, path) {
        ("GET", "/student/home") => course_selection::handle_academic_home(state),
        ("GET", "/student/sso/login") | ("GET", "/student/ldap/login") => {
            course_selection::handle_academic_login(state)
        }
        ("GET", "/student/for-std/course-select") => {
            course_selection::handle_course_select_entry(state)
        }
        ("GET", "/student/for-std/lesson-search") => course_selection::handle_catalog_entry(),
        ("GET", "/student/ws/select-department/departments/getAllByIsOpenCourse") => {
            course_selection::handle_catalog_departments(state)
        }
        ("GET", "/student/ws/teacher/query-by-term") => {
            course_selection::handle_catalog_teachers(state, query)
        }
        ("GET", "/student/for-std/extra-system/newcapec-experiment/course/stu") => {
            lab_selection::handle_lab_entry(state)
        }
        ("GET", p) if p.starts_with("/student/for-std/lesson-search/index/") => {
            course_selection::handle_catalog_index_page(state)
        }
        ("GET", p) if p.starts_with("/student/for-std/lesson-search/semester/") => {
            let rest = &p["/student/for-std/lesson-search/semester/".len()..];
            let semester_id = rest.split('/').next().unwrap_or("321");
            course_selection::handle_catalog_search(state, semester_id, query)
        }
        _ => json_response(
            StatusCode::NOT_FOUND,
            &json!({
                "ok": false,
                "error": "Mock route not found",
                "method": method,
                "path": path
            }),
        ),
    }
}

async fn handle_connection(mut stream: TcpStream, state: SharedState) {
    let req = match tokio::time::timeout(Duration::from_secs(10), read_http_request(&mut stream)).await {
        Ok(Ok(req)) => req,
        _ => {
            let resp = json_response(
                StatusCode::BAD_REQUEST,
                &json!({ "ok": false, "error": "Bad HTTP request" }),
            );
            let _ = stream.write_all(&resp.into_bytes()).await;
            return;
        }
    };

    if !req.path.starts_with("/__mock/") {
        let latency_ms = state.read().expect("mock state lock").config.latency_ms;
        if latency_ms > 0 {
            tokio::time::sleep(Duration::from_millis(latency_ms)).await;
        }
    }

    let lab_token = req.headers.get("x-access-token").map(|s| s.as_str());
    let resp = dispatch(&state, &req.method, &req.path, &req.query, &req.body, lab_token);
    let _ = stream.write_all(&resp.into_bytes()).await;
    let _ = stream.shutdown().await;
}

pub async fn serve_listener(listener: TcpListener, state: SharedState) -> io::Result<()> {
    loop {
        let (stream, _) = listener.accept().await?;
        let state = state.clone();
        tokio::spawn(async move {
            handle_connection(stream, state).await;
        });
    }
}

pub async fn start_background(
    addr: SocketAddr,
) -> io::Result<(SocketAddr, SharedState, tokio::task::JoinHandle<()>)> {
    let listener = TcpListener::bind(addr).await?;
    let bound = listener.local_addr()?;
    let state = create_shared_state();
    let server_state = state.clone();
    let handle = tokio::spawn(async move {
        let _ = serve_listener(listener, server_state).await;
    });
    Ok((bound, state, handle))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::state::MOCK_STUDENT_ID;

    fn read_json(resp: HttpResponse) -> Value {
        serde_json::from_slice(&resp.body).unwrap()
    }

    fn read_text(resp: HttpResponse) -> String {
        String::from_utf8(resp.body).unwrap()
    }

    #[test]
    fn course_selection_full_flow_select_and_drop() {
        let state = create_shared_state();

        let entry = dispatch(&state, "GET", "/student/for-std/course-select", "", b"", None);
        assert_eq!(entry.status(), StatusCode::OK);
        let html = read_text(entry);
        assert!(html.contains("https://bkjwtest.guet.edu.cn/course-selection/?token="));

        let turns = read_json(dispatch(
            &state,
            "GET",
            &format!("/course-selection-api/api/v1/student/course-select/open-turns/{MOCK_STUDENT_ID}"),
            "",
            b"",
            None,
        ));
        assert_eq!(turns["result"], false);
        assert_eq!(turns["data"].as_array().unwrap().len(), 3);

        let pred_body = serde_json::to_vec(&json!({
            "studentAssoc": MOCK_STUDENT_ID,
            "courseSelectTurnAssoc": 9101,
            "requestMiddleDtos": [{"lessonAssoc": 900103, "virtualCost": 0, "scheduleGroupAssoc": 9001031}]
        }))
        .unwrap();
        let pred = read_json(dispatch(
            &state,
            "POST",
            "/course-selection-api/api/v1/student/course-select/add-predicate",
            "",
            &pred_body,
            None,
        ));
        let pred_id = pred["data"].as_str().unwrap();
        let pred_res = read_json(dispatch(
            &state,
            "GET",
            &format!("/course-selection-api/api/v1/student/course-select/predicate-response/{MOCK_STUDENT_ID}/{pred_id}"),
            "",
            b"",
            None,
        ));
        assert_eq!(pred_res["data"]["success"], true);

        let add = read_json(dispatch(
            &state,
            "POST",
            "/course-selection-api/api/v1/student/course-select/add-request",
            "",
            &pred_body,
            None,
        ));
        let act_id = add["data"].as_str().unwrap();
        let act_res = read_json(dispatch(
            &state,
            "GET",
            &format!("/course-selection-api/api/v1/student/course-select/add-drop-response/{MOCK_STUDENT_ID}/{act_id}"),
            "",
            b"",
            None,
        ));
        assert_eq!(act_res["data"]["success"], true);

        let counts = read_json(dispatch(
            &state,
            "GET",
            "/course-selection-api/api/v1/student/course-select/std-count",
            "lessonIds=900103",
            b"",
            None,
        ));
        assert_eq!(counts["data"]["900103"], 56);

        let drop_body = serde_json::to_vec(&json!({
            "studentAssoc": MOCK_STUDENT_ID,
            "courseSelectTurnAssoc": 9101,
            "lessonAssocs": [900103]
        }))
        .unwrap();
        let drop_req = read_json(dispatch(
            &state,
            "POST",
            "/course-selection-api/api/v1/student/course-select/drop-request",
            "",
            &drop_body,
            None,
        ));
        let drop_id = drop_req["data"].as_str().unwrap();
        let drop_res = read_json(dispatch(
            &state,
            "GET",
            &format!("/course-selection-api/api/v1/student/course-select/add-drop-response/{MOCK_STUDENT_ID}/{drop_id}"),
            "",
            b"",
            None,
        ));
        assert_eq!(drop_res["data"]["success"], true);
    }

    #[test]
    fn catalog_pagination_and_filters() {
        let state = create_shared_state();
        let page1 = read_json(dispatch(
            &state,
            "GET",
            "/student/for-std/lesson-search/semester/321/search/224039",
            "queryPage__=1,100",
            b"",
            None,
        ));
        let total = page1["_page_"]["totalRows"].as_u64().unwrap();
        assert!(total > 100);
        assert_eq!(page1["data"].as_array().unwrap().len(), 100);

        let page2 = read_json(dispatch(
            &state,
            "GET",
            "/student/for-std/lesson-search/semester/321/search/224039",
            "queryPage__=2,100",
            b"",
            None,
        ));
        assert_eq!(
            page1["data"].as_array().unwrap().len() + page2["data"].as_array().unwrap().len(),
            total as usize
        );
    }

    #[test]
    fn lab_selection_group_and_item_bundle_flows() {
        let state = create_shared_state();
        let token = Some("mock-lab-access-token-224039");

        let select_group = read_json(dispatch(
            &state,
            "GET",
            "/guet-lab-system/schedule/ScheduleItemBySubject/stuSelectGroup",
            "taskId=lab-task-101&groupId=grp-101-a&selectWey=1",
            b"",
            token,
        ));
        assert_eq!(select_group["success"], true);

        let subjects = read_json(dispatch(
            &state,
            "GET",
            "/guet-lab-system/experiment/mesTeachTask/getSubjectSelectionList",
            "taskId=lab-task-101",
            b"",
            token,
        ));
        assert_eq!(subjects["result"][0]["hasSelect"], true);

        let drop_group = read_json(dispatch(
            &state,
            "GET",
            "/guet-lab-system/schedule/ScheduleItemBySubject/stuDropCourseByGroup",
            "taskId=lab-task-101&groupId=grp-101-a",
            b"",
            token,
        ));
        assert_eq!(drop_group["success"], true);

        let select_items = read_json(dispatch(
            &state,
            "GET",
            "/guet-lab-system/schedule/ScheduleItemBySubject/stuSelectItem",
            "taskId=lab-task-102&itemIds=item-203-1a,item-203-1b&stuId=224039&selectWey=1",
            b"",
            token,
        ));
        assert_eq!(select_items["success"], true);

        let drop_subj = read_json(dispatch(
            &state,
            "GET",
            "/guet-lab-system/schedule/ScheduleItemBySubject/stuDropCourse",
            "taskId=lab-task-102&subjectId=subj-203&stuId=224039",
            b"",
            token,
        ));
        assert_eq!(drop_subj["success"], true);

        let reset = read_json(dispatch(&state, "POST", "/__mock/reset", "", b"", None));
        assert_eq!(reset["ok"], true);
    }

    #[tokio::test]
    async fn tcp_server_serves_health_over_loopback() {
        let (addr, _state, handle) = start_background("127.0.0.1:0".parse().unwrap()).await.unwrap();
        let mut client = TcpStream::connect(addr).await.unwrap();
        client
            .write_all(b"GET /__mock/health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
            .await
            .unwrap();
        let mut raw = Vec::new();
        client.read_to_end(&mut raw).await.unwrap();
        let text = String::from_utf8(raw).unwrap();
        assert!(text.starts_with("HTTP/1.1 200 OK"));
        assert!(text.contains("fc-mock-academic-server"));
        handle.abort();
    }
}
