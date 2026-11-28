"use client";

import { MoreVertical, Pencil, Trash2, Layers } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

export function TableActionsDropdown({
  onEdit,
  onGallery,
  onDelete,
  deleteDisabled,
}: {
  onEdit?: () => void;
  onGallery?: () => void;
  onDelete?: () => void;
  deleteDisabled?: boolean;
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon"
          className="h-8 w-8 text-muted"
          onClick={(e) => e.stopPropagation()}
        >
          <MoreVertical className="h-4 w-4" />
          <span className="sr-only">Actions</span>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-40">
        {onGallery ? (
          <DropdownMenuItem onClick={(e) => { e.stopPropagation(); onGallery(); }} className="gap-2">
            <Layers className="h-4 w-4" /> Gallery
          </DropdownMenuItem>
        ) : null}
        {onEdit ? (
          <DropdownMenuItem onClick={(e) => { e.stopPropagation(); onEdit(); }} className="gap-2">
            <Pencil className="h-4 w-4" /> Edit
          </DropdownMenuItem>
        ) : null}
        {onDelete ? (
          <DropdownMenuItem
            disabled={deleteDisabled}
            onClick={(e) => { e.stopPropagation(); onDelete(); }}
            className="gap-2 text-destructive focus:text-destructive"
          >
            <Trash2 className="h-4 w-4" /> Delete
          </DropdownMenuItem>
        ) : null}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
