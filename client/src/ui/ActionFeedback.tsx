import React from "react";
import {Check} from "lucide-react";
export function ActionFeedback({message,completed}:{message:string;completed:readonly string[]}){
 if(!message)return null;
 return <p role="status" className="action-feedback" title={message}>{completed.includes(message)?<><Check size={20} aria-hidden="true"/><span>{message}</span></>:message}</p>;
}
