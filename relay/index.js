import { DurableObject } from "cloudflare:workers";
import worker, { counter } from "./worker.js";

export default worker;
export class Count extends counter(DurableObject) {}
