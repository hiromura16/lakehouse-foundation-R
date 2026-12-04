// 構成の読み込みと疎通は表示処理から分け、全リクエストを同一オリジンに限定する。
async function getJSON(path) {
  const response = await fetch(path, {
    cache: "no-store",
    signal: AbortSignal.timeout(5000),
  });
  if (!response.ok) {
    throw new Error("配置設定を取得できません");
  }
  return response.json();
}

export async function loadServices() {
  const [services, ports] = await Promise.all([
    getJSON("services.json"),
    getJSON("ports.json"),
  ]);
  const ids = new Set();
  for (const entry of services) {
    if (
      !/^[a-z][a-z0-9-]*$/.test(entry.id)
      || ids.has(entry.id)
      || !["automation", "observe", "data"].includes(entry.category)
      || (entry.path !== null && !/^\/(?![\/\\])/.test(entry.path))
    ) {
      throw new Error("サービス定義を確認してください");
    }
    ids.add(entry.id);
  }
  return {services, ports};
}

export async function readHealth(services) {
  const checks = await Promise.all(services.map(async ({id}) => {
    try {
      const answer = await fetch("status/" + id, {
        cache: "no-store",
        signal: AbortSignal.timeout(5500),
      });
      return [id, answer.ok];
    } catch {
      return [id, false];
    }
  }));
  return Object.fromEntries(checks);
}
