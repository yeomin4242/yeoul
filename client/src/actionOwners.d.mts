export interface ActionItem {text:string;indent:number;children:ActionItem[]}
export interface ActionGroup {key:string;owner:string|null;items:ActionItem[]}
export function isActionHeading(text:string):boolean;
export function groupActions(items:ActionItem[]):{groups:ActionGroup[];hasNamedOwner:boolean};
