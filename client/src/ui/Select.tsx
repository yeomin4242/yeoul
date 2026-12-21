import React, {forwardRef, type SelectHTMLAttributes} from 'react';
import {ChevronDown} from 'lucide-react';

// Retain the native select's keyboard, label, form and option semantics while
// controlling its WebKit appearance consistently with the other input controls.
export const Select=forwardRef<HTMLSelectElement,SelectHTMLAttributes<HTMLSelectElement>>(function Select(props,ref){
 return <span className="select-control"><select {...props} ref={ref}/><ChevronDown aria-hidden="true" size={16}/></span>;
});
