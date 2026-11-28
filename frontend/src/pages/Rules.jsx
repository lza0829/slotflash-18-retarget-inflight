import React, { useEffect, useState } from "react";
import { api } from "../api";

const ARMS = ["跟快照", "跟最新"];

export default function Rules() {
  const [settings, setSettings] = useState({});
  const [events, setEvents] = useState([]);

  const load = () => {
    api.settings().then(setSettings);
    api.events().then(setEvents);
  };
  useEffect(() => {
    load();
  }, []);

  const arm = settings.target_follow_mode || "跟快照";
  const rows = Object.entries(settings || {});

  return (
    <div className="stack">
      <section className="panel">
        <h1>板规</h1>
        <p className="muted">全局默认、校验门槛与超时口径，供写闪与启动链旁读。</p>
        <h2>在途改目标跟随臂</h2>
        <p className="muted">
          全局同一时刻只贯彻一种：跟快照=在途改标被拒并留痕，校验屏跟单内锁定目标；跟最新=在途单跟新目标，跟随留可核流水。
        </p>
        <div className="row">
          {ARMS.map((a) => (
            <button
              key={a}
              className={`btn ${a === arm ? "active" : ""}`}
              disabled={a === arm}
              onClick={() => api.setFollowArm(a).then(load)}
            >
              {a}
              {a === arm ? "（当前）" : ""}
            </button>
          ))}
        </div>
        <table className="table">
          <thead>
            <tr>
              <th>项</th>
              <th>值</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={2} className="muted">
                  暂无板规
                </td>
              </tr>
            ) : (
              rows.map(([k, v]) => (
                <tr key={k}>
                  <td>{k}</td>
                  <td className="mono">{String(v)}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </section>
      <section className="panel">
        <h2>事件</h2>
        <table className="table">
          <thead>
            <tr>
              <th>时</th>
              <th>类</th>
              <th>引用</th>
              <th>详情</th>
            </tr>
          </thead>
          <tbody>
            {events.map((e) => (
              <tr key={e.id}>
                <td>{e.at}</td>
                <td>{e.kind}</td>
                <td>{e.ref}</td>
                <td>{e.detail}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
