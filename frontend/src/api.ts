/** 同源 API 的可读错误类型；避免向界面回显验证输入或代理返回的 HTML。 */
export class HttpError extends Error {
  constructor(public readonly status: number, public readonly code: string, message: string) {
    super(message);
  }
}

export async function request<T>(path: string, body?: object, options?: Pick<RequestInit, "method" | "signal">): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, body === undefined ? options : {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      ...options,
    });
  } catch {
    throw new HttpError(0, "NETWORK_ERROR", "暂时无法连接服务，请检查后端是否已启动。");
  }
  const data = await response.json().catch(() => undefined);
  if (!response.ok) {
    const detail = data?.detail;
    const code = detail?.code ?? `HTTP_${response.status}`;
    const message = typeof detail?.message === "string" ? detail.message : "请求未完成";
    throw new HttpError(response.status, code, `${message}（${code}）`);
  }
  if (data === undefined) {
    throw new HttpError(response.status, "INVALID_RESPONSE", "服务未返回预期的 API 响应。");
  }
  return data as T;
}
