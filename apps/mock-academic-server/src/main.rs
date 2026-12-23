use fc_mock_academic_server::{serve_listener, state::create_shared_state};
use std::env;
use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use tokio::net::TcpListener;

fn parse_args() -> (IpAddr, u16) {
    let mut host = env::var("FC_MOCK_HOST")
        .ok()
        .and_then(|s| s.parse::<IpAddr>().ok())
        .unwrap_or(IpAddr::V4(Ipv4Addr::LOCALHOST));
    let mut port = env::var("FC_MOCK_PORT")
        .ok()
        .and_then(|s| s.parse::<u16>().ok())
        .unwrap_or(18765);

    let mut args = env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--host" => {
                if let Some(val) = args.next() {
                    if let Ok(parsed) = val.parse::<IpAddr>() {
                        host = parsed;
                    }
                }
            }
            "--port" => {
                if let Some(val) = args.next() {
                    if let Ok(parsed) = val.parse::<u16>() {
                        port = parsed;
                    }
                }
            }
            _ => {}
        }
    }
    (host, port)
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let (host, port) = parse_args();
    let addr = SocketAddr::new(host, port);
    let listener = TcpListener::bind(addr).await?;
    let bound = listener.local_addr()?;
    let state = create_shared_state();

    println!(
        "{{\"ok\":true,\"service\":\"fc-mock-academic-server\",\"url\":\"http://{}\",\"port\":{}}}",
        bound,
        bound.port()
    );

    tokio::select! {
        res = serve_listener(listener, state) => {
            if let Err(err) = res {
                eprintln!("mock server error: {err}");
                std::process::exit(1);
            }
        }
        _ = tokio::signal::ctrl_c() => {}
    }
    Ok(())
}
