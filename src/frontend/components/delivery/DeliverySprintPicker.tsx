import { useId, useState } from "react";
import {
  Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, FormControl, InputLabel,
  List, ListItemButton, ListItemText, MenuItem, Select, TextField, Typography,
} from "@mui/material";
import type { DeliverySprintContextTransportResponse } from "../../api/deliverySprintSchemas";
import { isCurrentDeliverySprint } from "../../state/deliverySelection";

type Props = Readonly<{
  choices: readonly DeliverySprintContextTransportResponse[];
  selectedId: string;
  selectedName?: string;
  disabled: boolean;
  loading: boolean;
  error?: string;
  search: string;
  onSearch(value: string): void;
  onSelect(id: string): void;
  onMore?: () => void;
  onRetry: () => void;
}>;

export function DeliverySprintPicker({ choices, selectedId, selectedName, disabled, loading, error,
  search, onSearch, onSelect, onMore, onRetry }: Props) {
  const id = useId();
  const [searchOpen, setSearchOpen] = useState(false);
  const today = new Date().toISOString().slice(0, 10);
  const selectedValue = selectedId === "" ? "" : `sprint:${selectedId}`;
  const selectedLabel = choices.find((choice) => choice.sprintId === selectedId)?.name ?? selectedName ?? selectedId;
  const closeSearch = () => {
    setSearchOpen(false);
    onSearch("");
  };

  return (
    <>
      <FormControl size="small" sx={{ width: "min(100%, 380px)" }}>
        <InputLabel id={id} shrink>Sprint</InputLabel>
        <Select labelId={id} label="Sprint" value={selectedValue} displayEmpty notched disabled={disabled}
          renderValue={() => selectedLabel || "Select a Sprint"}
          onChange={(event) => {
            if (event.target.value === "search") setSearchOpen(true);
            else onSelect(event.target.value.slice("sprint:".length));
          }}>
          <MenuItem value="search">Search sprints…</MenuItem>
          {selectedId !== "" && !choices.some((choice) => choice.sprintId === selectedId) && (
            <MenuItem value={selectedValue} disabled>{selectedLabel}</MenuItem>
          )}
          {choices.map((choice) => (
            <MenuItem key={choice.sprintId} value={`sprint:${choice.sprintId}`} disabled={loading || error !== undefined}>
              <Box>
                <Typography variant="body2">{choice.name}{isCurrentDeliverySprint(choice, today) ? " · Current" : ""}</Typography>
                <Typography variant="caption" color="text.secondary">{choice.startDate} – {choice.endDate}</Typography>
              </Box>
            </MenuItem>
          ))}
        </Select>
      </FormControl>
      <Dialog open={searchOpen} onClose={closeSearch} fullWidth maxWidth="sm" aria-labelledby={`${id}-search`}>
        <DialogTitle id={`${id}-search`}>Sprints</DialogTitle>
        <DialogContent>
          <TextField autoFocus fullWidth size="small" label="Search Sprints" value={search}
            onChange={(event) => onSearch(event.target.value)} sx={{ mt: 1 }} />
          {loading && <Typography role="status" sx={{ mt: 1 }}>Loading Sprint choices…</Typography>}
          {error !== undefined && (
            <Typography role="status" sx={{ mt: 1 }}>{error} <Button onClick={onRetry} disabled={loading}>Retry</Button></Typography>
          )}
          {!loading && error === undefined && choices.length === 0 && !onMore && <Typography sx={{ mt: 1 }}>No matching delivery Sprints.</Typography>}
          <List dense>
            {choices.map((choice) => (
              <ListItemButton key={choice.sprintId} selected={choice.sprintId === selectedId}
                disabled={disabled || loading || error !== undefined} onClick={() => {
                  onSelect(choice.sprintId);
                  closeSearch();
                }}>
                <ListItemText primary={`${choice.name}${isCurrentDeliverySprint(choice, today) ? " · Current" : ""}`}
                  secondary={`${choice.startDate} – ${choice.endDate}`} />
              </ListItemButton>
            ))}
          </List>
          {onMore !== undefined && <Button onClick={onMore} disabled={loading}>Load more Sprints</Button>}
        </DialogContent>
        <DialogActions><Button onClick={closeSearch}>Close</Button></DialogActions>
      </Dialog>
    </>
  );
}
